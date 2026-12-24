const $ = selector => document.querySelector(selector)
const modal = $('#modal'), drawer = $('#drawer')
const cloudMode = document.body.dataset.role === 'cloud'
const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, c => ({
  '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'
})[c])
const h = escapeHtml
const fixed = n => n == null ? '—' : Number(n).toFixed(2)
const money = n => '¥' + Number(n).toLocaleString('zh-CN',{maximumFractionDigits:2})
const time = s => h(s?.replace('T',' ').slice(0,19))
const platform = {xianyu:'闲鱼',pdd:'拼多多'}
const editions = {regular:'通贩',pb_limited:'PB网限'}
const metrics = {mainstream:'主流价',low_cluster:'低位均价',min:'最低价'}
const grades = {RG:'RG',MG:'MG',PG:'PG'}
const icons = {
  person:'M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0M4 21v-2a6 6 0 0 1 6-6h4a6 6 0 0 1 6 6v2z',
  plug:'M9 3v5m6-5v5M5 8h14m-12 0v4a5 5 0 0010 0V8m-5 9v5',
  sync:'M21 4v6h-6M3 20v-6h6M4 9a8.5 8.5 0 0116-1l1 2M3 14l1 2a8.5 8.5 0 0016-1',
  gear:'M19.67 8.82L20.05 9.99L22.27 10.37L22.27 13.63L20.05 14.01L19.67 15.18L19.11 16.27L20.41 18.11L18.11 20.41L16.27 19.11L15.18 19.67L14.01 20.05L13.63 22.27L10.37 22.27L9.99 20.05L8.82 19.67L7.73 19.11L5.89 20.41L3.59 18.11L4.89 16.27L4.33 15.18L3.95 14.01L1.73 13.63L1.73 10.37L3.95 9.99L4.33 8.82L4.89 7.73L3.59 5.89L5.89 3.59L7.73 4.89L8.82 4.33L9.99 3.95L10.37 1.73L13.63 1.73L14.01 3.95L15.18 4.33L16.27 4.89L18.11 3.59L20.41 5.89L19.11 7.73Z M15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0',
  edit:'M4 16L17 3l4 4L8 20l-5 1zM14 6l4 4',
  box:'M12 2L2 7v10l10 5 10-5V7zM2 7l10 5 10-5M12 12v10M7 5l10 5',
  trend:'M2 18l7-8 5 4 8-10m-7 0h7v7',
  bars:'M4 20v-7h3v7zM11 20V4h3v16zM18 20V9h3v11z',
  tag:'M3 3h9l10 10-9 9L3 12zM9 8a1 1 0 11-2 0 1 1 0 112 0',
  star:'M12 2l3 6.5 7 1-5 5 1 7-6-3.5-6 3.5 1-7-5-5 7-1z',
  sun:'M17 12a5 5 0 11-10 0 5 5 0 1110 0M12 1v2m0 18v2M1 12h2m18 0h2M4 4l2 2m12 12 2 2M4 20l2-2M18 6l2-2',
  moon:'M20 15A9 9 0 019 3a9.5 9.5 0 1011 12'
}
const icon = key => `<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${icons[key]}"/></svg>`
document.querySelectorAll('[data-icon]').forEach(b=>b.insertAdjacentHTML('afterbegin',icon(b.dataset.icon)))
function theme(light) {
  document.documentElement.classList.toggle('light',light)
  $('[data-a=theme]').innerHTML = icon(light?'moon':'sun')
}
theme(localStorage.theme!=='dark')

const btn = (a,label,value='',cls='') => `<button type="button" data-a="${h(a)}" data-v="${h(value)}" class="${cls}">${h(label)}</button>`
const select = (name,options,value,label=name) => `<select name="${name}" aria-label="${h(label)}">${Object.entries(options).map(([k,v])=>`<option value="${h(k)}" ${String(value)===k?'selected':''}>${h(v)}</option>`).join('')}</select>`
const segment = (name,options,value) => `<div class="segment">${Object.entries(options).map(([k,v])=>btn(name,v,k,k===value?'active':'')).join('')}</div>`
const tag = (text,cls='edition') => `<span class="tag ${h(cls)}">${h(text)}</span>`
const badges = k => tag(k.grade,k.grade)+' '+tag(editions[k.edition_type],'edition '+k.edition_type)
const star = k => `<button type="button" class="star ${k.is_watchlist?'on':''}" aria-label="切换关注" aria-pressed="${!!k.is_watchlist}" data-a="star" data-v="${Number(k.id)}">${k.is_watchlist?'★':'☆'}</button>`
function link(url,label) {
  if (!/^https?:\/\//i.test(url) || !URL.canParse(url)) return h(label)
  return `<a href="${h(url)}" target="_blank" rel="noopener noreferrer">${h(label)}</a>`
}
const links = k => link(k.xianyu_url,'闲鱼')+' '+link(k.pdd_url,'拼多多')
function toast(message,error=false) {
  $('.notice')?.remove()
  const el = document.createElement('div')
  el.className = 'notice '+(error?'red':'green')
  el.role = 'status'
  el.textContent = message
  ;(modal.open?modal:drawer.open?drawer:document.body).append(el)
  setTimeout(()=>el.remove(),error?6000:2900)
}
const fail = e => toast(e.message || '操作失败，请重试',true)
async function api(url,method='GET',data) {
  const file = data instanceof FormData
  const res = await fetch(url,{method,headers:file?{}:{'Content-Type':'application/json'},
    body:file?data:JSON.stringify(data)}).catch(()=>{throw Error(cloudMode?'无法连接服务器，请稍后重试':'无法连接本地服务，请检查启动窗口')})
  const result = await res.json().catch(()=>null)
  if (!res.ok || !result) {
    const msg = result?.detail
    throw Error('操作失败 · '+(typeof msg==='string'?msg:Array.isArray(msg)?'请检查输入格式和数值范围':'服务异常 '+res.status))
  }
  return result
}
const post = (url,data)=>api(url,'POST',data)
const query = {grade:'all',edition_type:'all',platform:'all',metric:'mainstream',sort:'suan_asc',q:'',
  buy_only:false,watchlist_only:false,priced_only:false}
let overview, kits=[], page=1, revision=0, searchTimer
const pageSize=50

// Compare the generated markup, since images and controls can modify the live DOM.
const renderedMarkup = new WeakMap()
function patchHTML(element, markup) {
  if (renderedMarkup.get(element) === markup) return
  element.innerHTML = markup
  renderedMarkup.set(element, markup)
}

// Reconcile visible models by ID, retaining nodes and loaded images across refreshes.
function renderModels(container, models, tagName, update, empty) {
  const existing = new Map(Array.from(container.children, node => [node.dataset.modelId, node]))
  if (!models.length) {
    if (container.children.length !== 1 || container.firstElementChild.dataset.modelId !== undefined)
      container.innerHTML = empty
    return
  }
  const wanted = new Set(models.map(model => String(model.id)))
  for (const child of Array.from(container.children)) {
    if (!wanted.has(child.dataset.modelId)) child.remove()
  }
  let next = container.firstElementChild
  for (const model of models) {
    const key = String(model.id)
    let node = existing.get(key)
    if (!node) {
      node = document.createElement(tagName)
      node.dataset.modelId = key
    }
    update(node, model)
    if (node !== next) container.insertBefore(node, next)
    next = node.nextElementSibling
  }
}

function summary() {
  const o=overview, fx=o.fx, rate=fixed(fx.suan_rate)
  const cached=fx.source==='fallback'||fx.rate_date!==new Date().toLocaleDateString('sv-SE')
  const source=fx.source==='manual'?'手动覆盖':cached?'缓存':'实时'
  patchHTML($('#rate'),`<i></i>${source}汇率 &nbsp; 100 JPY = <strong>¥${rate}</strong>`)
  $('#rate').title=time(fx.fetched_at)
  patchHTML($('#cards'),[
    ['收录模型',o.total_kits,'box','blue','all'],
    ['已有报价',o.priced_kits,'bars','cyan','priced'],
    ['当前好价',o.buy_now_count,'tag','green','deals'],
    ['我的关注',o.watchlist_count,'star','gold','watched']
  ].map(([name,count,key,color,preset])=>
    `<button type="button" class="card" data-a="preset" data-v="${preset}"><span><small>${name}</small><b>${Number(count)}</b></span><span class="${color}">${icon(key)}</span></button>`
  ).join(''))
  syncCards()

  $('#preview').hidden=!o.has_demo
  if(cloudMode) $('#cloudAccount').textContent=o.account?'账户 · '+o.account:'登录 / 注册'
}
function syncCards() {
  const mode=query.watchlist_only&&!query.buy_only?'watched':query.buy_only?'deals':query.priced_only&&!query.watchlist_only?'priced':!query.buy_only&&!query.watchlist_only&&!query.priced_only?'all':''
  document.querySelectorAll('#cards .card').forEach(c=>c.classList.toggle('active',c.dataset.v===mode))
}
function controls() {
  syncCards()
  $('#filterBtn').classList.toggle('active',query.platform!=='all'||query.edition_type!=='all'||query.buy_only||query.watchlist_only||query.priced_only)
  patchHTML($('#grades'),Object.entries({all:'全部',...grades}).map(([g,label])=>
    `<button data-a="grade" data-v="${g}" class="${query.grade===g?'active':''}">${label}<small>${g==='all'?overview.total_kits:overview.grade_counts[g]}</small></button>`).join(''))
  patchHTML($('#filters'),
    segment('platform',{all:'双平台综合',xianyu:'仅看闲鱼',pdd:'仅看拼多多'},query.platform)+
    segment('edition_type',{all:'全部版本',...editions},query.edition_type)+
    segment('metric',metrics,query.metric)+'<div class="grow"></div>'+

    Object.entries({buy_only:'只看好价',watchlist_only:'只看关注',priced_only:'仅看有报价'}).map(([key,label])=>btn('toggle',label,key,'chip '+(query[key]?'active':''))).join('')+
    (cloudMode?'':btn('autoPage','抓当前页闲鱼','','accent'))
  )
  $('#best').textContent=(platform[query.platform]||'综合')+metrics[query.metric]
}
function spark(k) {
  const values=k.sparkline.filter(Number.isFinite), d=k.price_delta_7d
  if (!values.length && d==null) return '—'
  const lo=Math.min(...values), span=Math.max(...values)-lo
  const points=k.sparkline.map((v,i)=>v==null?null:[3+i*14,span?24-(v-lo)*20/span:14]).filter(Boolean)
  const color=d==null||d===0?'muted':d<0?'green':'red'
  return `<div class="${color}"><svg class="spark" viewBox="0 0 90 28"><polyline points="${points.join(' ')}" fill="none" stroke="currentColor" stroke-width="2"/>${points.map(([x,y])=>`<circle cx="${x}" cy="${y}" r="2" fill="currentColor"/>`).join('')}</svg>${d==null?'':tag((d<0?'-':d>0?'+':'')+money(Math.abs(d)),color)}</div>`
}
const priceField = m => m==='min'?'min_price':m==='mainstream'?'mainstream_price':'low_cluster_avg'
function xianyuSummary(k) {
  const min=k.xianyu_min_price_cny??k.xianyu?.min_price_cny
  const ms=k.xianyu_mainstream_price_cny??k.xianyu?.mainstream_price_cny
  if(min==null&&ms==null)return ''
  const parts=[]
  if(min!=null)parts.push(`最低 ${money(min)} (${fixed(k.xianyu_min_suan??k.xianyu?.min_suan)}算)`)
  if(ms!=null)parts.push(`主流 ${money(ms)} (${fixed(k.xianyu_mainstream_suan??k.xianyu?.mainstream_suan)}算)`)
  return `<small class="xy-summary">闲鱼${parts.join(' · ')}</small>`
}
function quote(k,p) {
  const m=query.metric,key=priceField(m)+'_cny',s=k[p],price=s?.[key]
  const other=k[p==='xianyu'?'pdd':'xianyu']?.[key]
  const label=tag(platform[p],p)
  if(price==null)return label+'<span class="pending-price">待自动抓价</span>'
  const items=(k[p+'_links']||[]).filter(r=>/^https?:\/\//i.test(r.item_url)&&URL.canParse(r.item_url))
  const chips=items.length?`<div class="price-links">${items.map(r=>
    `<a class="plink ${r.in_low_cluster?'cluster':''}" href="${h(r.item_url)}" target="_blank" rel="noopener noreferrer" title="${h(r.title)}">${money(r.price_cny)} ↗</a>`
  ).join('')}</div>`:''
  const extra=p==='xianyu'&&s.min_price_cny!=null
    ?`<small>最低价 ${money(s.min_price_cny)} (${fixed(s.min_suan)}算)${s.mainstream_price_cny!=null?` · 主流价 ${money(s.mainstream_price_cny)} (${fixed(s.mainstream_suan)}算)`:''}</small>`:''
  return label+(other!=null&&price<=other?tag('更低','green'):'')+
    `<b title="${h(s.snapshot_date)}">${money(price)}</b><small>${fixed(s[m+'_suan'])} 算 · ${Number(s.valid_count)}条</small>${extra}${chips}`
}
function headline(k) {
  if(k.price_cny==null) return '<small>暂无报价</small>'
  const signal={BUY_NOW:'好价',WATCH:'接近',HIGH:'偏高'}[k.buy_signal]
  const d=k.suan_delta
  return `<b>${money(k.price_cny)}</b> ${tag(fixed(k.suan)+' 算 · '+signal,k.buy_signal)}
    <small>${h(metrics[query.metric])} · ${d===0?'与汇率持平':(d<0?'低于汇率 ':'高于汇率 +')+fixed(Math.abs(d))+'算'}</small>`
}
const visibleKits=()=>kits.slice((page-1)*pageSize,page*pageSize)
let layout=localStorage.kitLayout==='list'?'list':'grid'
let covers={}
function coverFor(k){
  const info=covers[k.slug]
  return info && info[3]===k.name_en ? info : null
}
function coverCredit(cover){
  const [id,,source]=cover
  const url=new URL(source)
  const dalong=url.hostname==='www.dalong.net'
  const href=dalong?new URL(id+'_i.htm',url):url
  return `<a target="_blank" rel="noopener noreferrer" href="${h(href.href)}">包装图来源 · ${h(url.hostname.replace(/^www\./,''))} ↗</a>`
}
function artwork(k){
  const cover=coverFor(k)
  if(!cover)return `<span class="no-cover">${icon('box')}暂无封绘</span>`
  const [id,mode]=cover
  const path='/static/covers/'+encodeURIComponent(id)+'.jpg'
  return `<span class="art ${h(mode)}"><img loading="lazy" decoding="async" src="${path}" alt="${h(k.name_zh)}${mode==='full'?'封绘':'包装实拍'}"></span>`
}
function cardSignal(signal) {
  const label={BUY_NOW:'好价',WATCH:'接近',HIGH:'偏高'}[signal]
  return label ? tag(label,signal) : ''
}
function cardPlatform(k,p) {
  const snapshot=k[p]
  const metric=query.metric
  const price=snapshot?.[priceField(metric)+'_cny']
  const secondary=metric==='min'?'mainstream':'min'
  const secondaryPrice=snapshot?.[priceField(secondary)+'_cny']
  const label={min:'最低',mainstream:'主流',low_cluster:'低位均价'}
  return `<div class="tile-platform ${p}${query.platform===p?' selected':''}">
    <span class="tile-platform-name">${platform[p]}</span>
    ${price==null?'<strong class="tile-missing">暂无报价</strong>':
      `<span class="tile-platform-metric"><span class="platform-metric-label">${label[metric]} </span><strong>${money(price)}</strong><span class="platform-suan"> (${fixed(snapshot[metric+'_suan'])}算)</span></span>`}
    ${secondaryPrice==null?'':`<span class="tile-platform-metric"> · ${label[secondary]} ${money(secondaryPrice)}</span>`}
  </div>`
}
function cardQuote(k) {
  const metric=query.metric
  const combined=k.all
  const price=combined?.[priceField(metric)+'_cny']??(query.platform==='all'?k.price_cny:null)
  const suan=combined?.[metric+'_suan']??(query.platform==='all'?k.suan:null)
  return `<div class="tile-platforms">${cardPlatform(k,'xianyu')}${cardPlatform(k,'pdd')}</div>
  <div class="tile-quote">
    <div class="tile-total-label"><small>综合${metrics[metric]}</small>${btn('detail','详情 ›',k.id,'flat')}</div>
    <div class="tile-total-amount">
      ${price==null?'<strong class="tile-missing">暂无报价</strong>':
        `<b>${money(price)}</b><small>${fixed(suan)} 算</small>`}
      ${cardSignal(k.all_buy_signal??(query.platform==='all'?k.buy_signal:null))}
    </div>
  </div>`
}
function updateTile(node,k) {
  if (!node.firstElementChild) {
    node.className = 'tile'
    node.innerHTML = '<button class="artwork" data-a="detail"></button><div class="tile-data"></div>'
  }
  const photo=coverFor(k)?.[1]
  const art=node.firstElementChild
  art.dataset.v=Number(k.id)
  art.setAttribute('aria-label', '查看 '+k.name_zh)
  patchHTML(art, artwork(k)+(photo&&photo!=='full'?'<span class="photo-label">包装实拍</span>':''))
  patchHTML(node.lastElementChild, `<div class="row">${badges(k)}<span class="grow"></span>${star(k)}</div>
    ${btn('detail',k.name_zh,k.id,'flat name')}
    <small>定价 ¥${Number(k.msrp_jpy).toLocaleString()} JPY · 折合 ¥${fixed(k.msrp_jpy*overview.fx.suan_rate/100)}</small>
    ${cardQuote(k)}`)
}
document.addEventListener('load',e=>{
  const img=e.target
  if(img.matches?.('.artwork .art img')){
    img.parentElement.style.setProperty('--cover-image','url('+JSON.stringify(img.currentSrc)+')')
  }
},true)
document.addEventListener('error',e=>{
  if(e.target.matches?.('.art img'))e.target.parentElement.outerHTML='<span class="no-cover">封绘加载失败</span>'
},true)
function render() {
  const total=Math.max(1,Math.ceil(kits.length/pageSize))
  page=Math.min(total,Math.max(1,page))
  const grid=layout==='grid'
  $('#gallery').hidden=!grid
  $('#tableView').hidden=grid
  document.querySelectorAll('.layout-switch button').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.v===layout)))
  const gallery=$('#gallery'), rows=$('#rows'), models=visibleKits()
  if(grid) {
    renderModels(gallery, models, 'div', updateTile, '<div class="empty">没有匹配的模型，请调整筛选条件</div>')
    rows.replaceChildren()
  } else {
    gallery.replaceChildren()
    renderModels(rows, models, 'tr', (row,k)=>patchHTML(row,`
      <td>${star(k)}</td>
      <td><div class="model"><span class="grade ${h(k.grade)}">${h(k.grade)}</span><div>${btn('detail',k.name_zh,k.id,'flat name')}<small>${h(k.code)}</small></div></div></td>
      <td>${h(editions[k.edition_type])}</td><td>¥${Number(k.msrp_jpy).toLocaleString()} <small class="currency">JPY</small></td>
      <td>¥${fixed(k.msrp_jpy*overview.fx.suan_rate/100)}</td><td>${headline(k)}${xianyuSummary(k)}</td><td>${spark(k)}</td>
      <td>${btn('detail','详情 ›',k.id,'flat')}</td>`),
      '<tr><td colspan="8" class="empty">没有匹配的模型，请调整筛选条件</td></tr>')
  }
  if($('#matchCount'))$('#matchCount').textContent=`共 ${kits.length} 款`
  patchHTML($('#pages'), `<small class="grow">共 ${kits.length} 款 · 每页 50 款</small>`+
    (page>1?btn('page','上一页',page-1):'')+`${page} / ${total}`+(page<total?btn('page','下一页',page+1):''))
}
async function list(reset=true) {
  const id=++revision
  controls()
  const rows=await api('/api/kits?'+new URLSearchParams(query))
  if(id!==revision)return
  kits=rows
  if(reset)page=1
  render()
}
let refreshId=0
async function refresh() {
  const id=++refreshId
  const data=await api('/api/overview')
  if(id!==refreshId)return
  overview=data
  if($("#prefRate"))$("#prefRate").textContent="100 日元 ≈ "+fixed(data.fx.suan_rate)+" 元"
  summary()
  await list(false)
}
$('#search').oninput=e=>{
  clearTimeout(searchTimer)
  query.q=e.target.value.trim()
  searchTimer=setTimeout(()=>list().catch(fail),220)
}
$('#sort').onchange=e=>{query.sort=e.target.value;list().catch(fail)}



function show(title,body,el=modal) {
  el.innerHTML=`<div class="row head"><h2>${h(title)}</h2>${btn('close','关闭 ×')}</div><div class="content">${body}</div>`
  if(!el.open)el.showModal()
  el.scrollTop=0
}
const field=(name,label,value='',type='text',attrs='')=>`<label>${h(label)}<input name="${name}" type="${type}" value="${h(value)}" ${attrs}></label>`
const number=(key,label,value,attrs='min="0.001" step="any"')=>field(key,label,value,'number',attrs)
const check=(key,label,value)=>`<label class="row"><input type="checkbox" name="${key}" ${value?'checked':''}>${h(label)}</label>`
const area=(name,label,value='',attrs='')=>`<label class="full">${h(label)}<textarea name="${name}" ${attrs}>${h(value)}</textarea></label>`
const choice=(name,label,opts,v)=>`<label>${h(label)}${select(name,opts,v,label)}</label>`
const submit=label=>`<button class="primary">${label}</button>`
const table=(headers,rows)=>`<div class="scroll space"><table><thead><tr>${headers.map(t=>`<th>${t}</th>`).join('')}</tr></thead><tbody>${rows.join('')||`<tr><td colspan="${headers.length}" class="empty">暂无记录</td></tr>`}</tbody></table></div>`

let kit,chart,trendData,samples,trendId=0,auditId=0
const view={days:'all',unit:'suan',measure:'mainstream',tab:'valid',source:'all',date:''}
const observer=new ResizeObserver(()=>chart?.resize())
function dispose() {
  observer.disconnect()
  chart?.dispose()
  chart=null
  trendId++
  auditId++
}
drawer.onclose=dispose
modal.onclose=()=>{
  if(!modal.open)modal.replaceChildren()
}
function detailHeader() {
  const cover=coverFor(kit)
  $('#summary').innerHTML=`${cover?`<div class="cover-detail">${artwork(kit)}${coverCredit(cover)}</div>`:''}<div class="row">${star(kit)}${badges(kit)} <b>${h(kit.code)}</b>
    税前 ${money(kit.msrp_jpy)} JPY <strong class="cyan">当前汇率折合 ¥${fixed(kit.fx_suan*kit.msrp_jpy/100)}</strong>
    ${kit.target_suan?tag('目标 '+fixed(kit.target_suan)+' 算','gold'):''}</div>
    <p>${h(kit.name_en)} · ${h(kit.series)} ${h(kit.msrp_note)}</p>
    <div class="row">${cloudMode?'':btn('edit','编辑模型')+btn('autoOne','抓闲鱼',kit.id,'accent')+btn('autoPddOne','抓拼多多',kit.id)}${links(kit)}</div><div class="row space"><div class="quote">${quote(kit,'xianyu')}</div><div class="quote">${quote(kit,'pdd')}</div></div>`
}
async function detail(id) {
  const item=await api(`/api/kits/${id}`)
  modal.close()
  dispose()
  kit=item
  Object.assign(view,{measure:query.metric,date:'',source:'all',tab:'valid'})
  const detailBody=`<div id="summary"></div>
    <article><h3>每日价格趋势</h3><div id="chartTools" class="row"></div><div id="chart"></div></article>
    <article><h3>${cloudMode?'报价':'报价样本核验'}</h3><div id="audit"></div></article>
    `
  const entryBody=`<details class="minor-entry"><summary>人工补录 / 纠错（一般无需使用）</summary>${segment('entryMode',{manual:'单条录价',paste:'粘贴批量报价'},'manual')}
    <form class="grid" id="manual">${choice('platform','平台',platform)}${number('price_cny','人民币价格 (¥)','','required min=".01" step=".01"')}
      ${field('title','商品标题',kit.name_zh+' 全新未拼')}${field('seller_name','卖家')}
      ${field('item_url','商品链接','','url')}${submit('保存报价')}</form>
    <div hidden id="pastePanel"><form class="grid" id="paste">${area('text','每行一条，例如「自由2.0 全新未拼 185」','','required')}
      ${choice('default_platform','默认平台',platform)}${check('skip_title_match','跳过标题匹配（已确认同款）')}${submit('导入报价')}</form></div></details>`
  show(kit.name_zh,detailBody+(cloudMode?'':entryBody),drawer)
  detailHeader()
  await Promise.all([trend(),audit()])
}
async function trend() {
  const id=++trendId
  const data=await api(`/api/kits/${kit.id}/trend?days=all`)
  if(id!==trendId)return
  trendData=data
  draw()
}
function draw() {
  const el=$('#chart'), yuan=view.unit==='cny'
  const key=yuan?priceField(view.measure):view.measure+'_suan'
  const data=trendData, colors=['#27becf','#e5a335','#9184ff']
  const platforms=Object.entries({all:'综合',...platform})
  const available=data.dates.map((_,i)=>i).filter(i=>
    platforms.some(([p])=>Number.isFinite(data[p][key][i])))
  const ranges={}
  for(const n of [14,30,90]) {
    if(available.length>n)ranges[n]=`近 ${n} 个报价日`
  }
  ranges.all=`全部 ${available.length} 天`
  const selected=view.days in ranges?view.days:'all'
  const indices=selected==='all'?available:available.slice(-Number(selected))
  const dates=indices.map(i=>data.dates[i])
  $('#chartTools').innerHTML=segment('days',ranges,selected)+
    segment('unit',{suan:'几算趋势 (算)',cny:'人民币价格 (¥)'},view.unit)+segment('measure',metrics,view.measure)
  const lines=platforms.map(([p,name],i)=>({
    name,type:'line',data:indices.map(index=>data[p][key][index]),symbol:'circle',symbolSize:5,connectNulls:true,
    lineStyle:{width:i?2:3},z:i?2:3,itemStyle:{color:colors[i]}
  }))
  const values=lines.flatMap(l=>l.data).filter(Number.isFinite)
  if(!values.length||!window.echarts) {
    chart?.dispose()
    chart=null
    el.innerHTML=`<div class="empty">${values.length?'本地图表组件未加载，请检查 ECharts 文件':'这段时间还没有有效报价，自动抓价后即可查看趋势'}</div>`
    return
  }
  if(!chart) {
    el.replaceChildren()
    chart=window.echarts.init(el)
    observer.observe(el)
  }
  const reference=(name,suan,color)=>{
    const yAxis=yuan?suan*kit.msrp_jpy/100:suan
    values.push(yAxis)
    return {yAxis,lineStyle:{color,type:'dashed',width:1.6},
      label:{position:name==='目标'?'insideStartTop':'end',formatter:name+' '+(yuan?'¥':'')+fixed(yAxis)+(yuan?'':' 算'),color}}
  }
  const css=getComputedStyle(document.documentElement)
  const refs=kit.fx_suan==null?[]:[reference('当前汇率',kit.fx_suan,css.getPropertyValue('--green'))]
  if(kit.target_suan!=null)refs.push(reference('目标',kit.target_suan,css.getPropertyValue('--amber')))
  lines[0].markLine={symbol:'none',silent:true,data:refs}
  const min=Math.min(...values),max=Math.max(...values),pad=Math.max((max-min)*.15,max*.02)
  const step=yuan?5:0.1
  const yMin=Math.max(0,Math.floor((min-pad)/step)*step)
  const yMax=Math.ceil((max+pad)/step)*step
  const color=css.getPropertyValue('--dim')
  chart.setOption({
    animation:false,color:colors,legend:{textStyle:{color}},grid:{left:64,right:150,bottom:36,top:44},
    tooltip:{trigger:'axis',renderMode:'richText',valueFormatter:v=>v==null?'—':yuan?'¥'+fixed(v):fixed(v)+' 算'},
    xAxis:{type:'category',data:dates,axisLabel:{color,formatter:s=>s.slice(5)}},
    yAxis:{type:'value',min:yMin,max:yMax,axisLabel:{color,formatter:fixed},
      splitLine:{lineStyle:{color:css.getPropertyValue('--line')}}},series:lines
  },true)
}
async function audit() {
  const id=++auditId, params=new URLSearchParams({platform:view.source})
  if(view.date)params.set('date',view.date)
  const data=await api(`/api/kits/${kit.id}/samples?${params}`)
  if(id!==auditId)return
  samples=data
  renderAudit()
}
function sampleTitle(row,expanded=false) {
  const chars=Array.from((row.title||'查看原商品').replace(/\s+/gu,' ').trim())
  if(cloudMode)return link(row.item_url,chars.join(''))
  const preview=chars.length>24?[...chars.slice(0,23),'…']:chars
  const shown=expanded?chars:preview
  const lines=[]
  for(let i=0;i<shown.length;i+=12)lines.push(shown.slice(i,i+12).join(''))
  return link(row.item_url,lines.join('\n'))
}
function quoteSource(row) {
  const name = platform[row.platform]
  if (cloudMode && row.source_method === 'edge_playwright') return h(name)
  const methods = {edge_playwright:'浏览器', manual:'手动', extension:'扩展', pdd_ddk:'多多进宝', third_party_api:'API'}
  return h(name + ' · ' + (methods[row.source_method] || row.source_method))
}
function renderAudit() {
  const {available_dates:dates,capture_date,valid,filtered}=samples
  $('#audit').innerHTML=`<div class="row">${select('date',dates.length?Object.fromEntries(dates.map(d=>[d,d])):{'':'暂无日期'},capture_date,'日期')}
    ${select('source',{all:'全部',...platform},view.source,'样本平台')}${cloudMode?'':btn('rebuild','重新聚合')}
    ${segment('tab',{valid:`有效样本 (${valid.length})`,filtered:`已过滤噪音 (${filtered.length})`},view.tab)}</div>`+
    table(['价格 / 几算','商品 / 卖家','核验结果','来源 / 时间',...(cloudMode?[]:['操作'])],samples[view.tab].map(r=>`<tr>
      <td><b>${money(r.price_cny)}</b><small>${fixed(r.suan)} 算</small></td>
      <td><div class="sample-title" title="${h(r.title)}">${sampleTitle(r)}</div>
        <small class="sample-seller">${h(r.seller_name)}</small>
        ${cloudMode||Array.from(r.title||"").length>24?btn('expandSample','展开标题',r.id,'flat expand-title'):''}</td>
      <td>${r.status!=='valid'?`<span class="red">${h(r.filter_reason)}</span>`:r.in_low_cluster?tag('计入低位均价','green'):'有效'}
        ${r.confidence==null?'':`<small title="${h(r.evidence)}">匹配置信度 ${Number(r.confidence)} / 100</small>`}</td>
      <td>${quoteSource(r)}
        <small>${time(r.captured_at)}</small></td>
      ${cloudMode?'':`<td>${btn('removeSample','删除',r.id,'flat red')}</td>`}</tr>`))
  if(cloudMode) updateTitleButtons()
}
function updateTitleButtons() {
  const titles = drawer.querySelectorAll('.sample-title:not(.expanded)')
  for(const title of titles){
    const button = title.parentElement.querySelector('.expand-title')
    button.hidden = title.scrollHeight <= title.clientHeight + 1
  }
}
if(cloudMode) window.addEventListener('resize', updateTitleButtons)
drawer.onchange=e=>{
  if(!e.target.closest('#audit'))return
  view[e.target.name]=e.target.value
  if(e.target.name==='source')view.date=''
  audit().catch(fail)
}
async function reloadData() {
  await refresh()
  if(drawer.open) {
    const item=await api(`/api/kits/${kit.id}`)
    if(!drawer.open||kit.id!==item.id)return
    kit=item
    detailHeader()
    await Promise.all([trend(),audit()])
  }
}


const extensionPath=()=>overview?.extension_path||'./extension'
function algoInfo() {
  show('参考价校验与低位聚类算法说明',`<article>
  <h3>参考价不是单个链接的价格</h3>
  <p>每次搜索闲鱼或拼多多时，系统会抓取该搜索页上的全部商品（通常 15～40 条链接），依次通过 4 道自动校验后才生成当日参考价：</p>
  <ol class="algo-list">
    <li><b>闲鱼求购 / 收货 / 展示贴自动拦截</b>：自动识别并剔除「收MG自由」「180收」「求购」「诚收」「高价回收」「只换不卖」「仅展示/不卖」等非真实出售贴。</li>
    <li><b>全新未拼 &amp; 正版万代过滤</b>：闲鱼抓价强制校验标明「全新/未拼/未拆」，并自动过滤定金、尾款、空盒、补件、杀肉、水贴、地台、素组/已拼二手、代工以及大班/高高/桃子等国产非万代商品（关键词可在「规则与设置」增删）。</li>
    <li><b>防串款 + 合理「几算」区间 + 防孤立引流低价</b>：校验比例与版本（如搜索 MG 自由2.0 时自动排除 RG 自由、强袭自由、彩透/电镀/PB限定版）；通贩过滤低于 2.5 算或高于 12.0 算的异常价（限定版上限 25.0 算）；若有效样本 ≥3 条且最低第 1 条比第 2 条便宜超 28%，标记为疑似引流低价不计入均价。</li>
    <li><b>主流价（默认参考价）与低位聚类均价</b>：默认展示主流价，即对校验通过的有效售价先做四分位距（IQR）去极值，再做双侧 15% 截尾均值（样本少于 5 条时取中位数或均值），减少个别极低价或极高价的影响；同时保留低位聚类均价（取最低价至 +4% 区间内最多前 5 条均值）与最低价，可在筛选器中切换查看。</li>
  </ol>
  <p class="space">提示：点开任意模型的<b>「详情/曲线」→「报价样本核验」</b>，可以逐条查看每一条原始闲鱼/拼多多链接、价格，以及哪些被标记为「计入低位均价」、哪些因为「求购/定金/串款」被拦截。</p>
  </article>`)
}
function guide() {
  show('浏览器采集插件指南',`<article>
  <h3>01　打开扩展管理</h3><p>在地址栏输入 edge://extensions 或 chrome://extensions，开启「开发者模式」。</p>
  <h3>02　加载解压缩的扩展</h3><p>选择下方目录，确认后将插件固定到工具栏。</p>
  <code>${h(extensionPath())}</code> ${btn('copy','复制路径')}
  <h3 class="space">03　采集并回传</h3><p>从看板打开闲鱼或拼多多，核对模型后用浮条或插件回传。多款可在插件内加载巡检队列，逐款打开。遇登录或验证请暂停并手动完成。</p></article>`)
}
function edit(k={}) {
  show(k.id?'编辑模型':'新增模型',`<form id="kit" data-id="${k.id||''}" class="grid">
    ${field('name_zh','中文名',k.name_zh,'text','required')}${field('name_en','英文名',k.name_en)}
    ${field('slug','唯一标识 slug',k.slug,'text','required')}${field('code','编号',k.code,'text','required')}
    ${choice('grade','比例',grades,k.grade)}${choice('edition_type','版本',editions,k.edition_type??'regular')}
    ${field('sub_line','子系列',k.sub_line??'Standard')}${field('series','作品系列',k.series)}
    ${number('msrp_jpy','税前日元发售价',k.msrp_jpy,'required min="1"')}${field('msrp_note','发售价备注',k.msrp_note)}
    ${number('release_year','发售年份',k.release_year,'step="1"')}${number('target_suan','目标算',k.target_suan)}
    ${number('min_valid_suan','有效几算下限',k.min_valid_suan)}${number('max_valid_suan','有效几算上限',k.max_valid_suan)}
    ${field('search_keyword_xianyu','闲鱼搜索词',k.search_keyword_xianyu,'text','required')}
    ${field('search_keyword_pdd','拼多多搜索词',k.search_keyword_pdd,'text','required')}
    ${area('match_tokens','匹配词 JSON，组间全部满足，组内任选，如 [["自由","freedom"],["2.0"]]',JSON.stringify(k.match_tokens||[]))}
    ${field('exclude_tokens','排除词，逗号分隔',k.exclude_tokens?.join(', '))}${field('notes','个人备注',k.notes)}
    ${check('is_watchlist','加入关注清单',k.is_watchlist)}
    <div class="row">${submit('保存模型')}${k.id?btn('delete','删除模型',k.id,'red'):''}</div></form>`)
}
function quoteTransfer(){
  return `<article><h3>报价导入与导出</h3>
    <form id="exportQuotes" class="row">
      ${select('scope',{valid:'仅有效报价',all:'全部样本（含已过滤）'},'valid','报价范围')}
      ${select('platform',{all:'全部平台',...platform},'all','导出平台')}
      ${select('format',{csv:'CSV 表格',json:'JSON 文件'},'csv','导出格式')}
      ${submit('导出报价')}</form>
    <form id="upload" class="row space"><input aria-label="报价文件" style="max-width:100%" type="file" name="file" accept=".csv,.json" required>
      ${submit('导入报价')}${btn('csv','下载 CSV 模板')}</form>
    <small>导出通贩与 PB 网限模型的历史报价。导入 CSV 或 JSON 时跳过重复记录，按当前规则重新核验。</small>
    <p role="status" id="transferResult"></p></article>`
}
const pddName=n=>localStorage.getItem('pddNote.'+n)||''
function pddProgress(jobs){
  const job=jobs.find(j=>active(j)&&j.current_platform==='pdd'&&j.scope.workers)
  for(const el of document.querySelectorAll('[data-pdd-progress]')){
    const worker=job?.scope.workers.find(w=>w.account===Number(el.dataset.pddProgress))
    el.textContent=worker?`已搜索 ${worker.done} 款 · 有效报价 ${worker.valid} 条 · ${worker.state==='recovering'?'自动恢复中':worker.state==='auto_cooling'?'冷却后自动继续':worker.state==='cooling'?'冷却中':worker.state==='verify'?'等待验证':job.status==='paused'?'已暂停':worker.state==='spacing'?'等待下一次搜索':worker.name||'等待分派'}`:''
  }
}
let pendingLimit=null
modal.addEventListener('close',()=>{pendingLimit=null})
function limitControl(saved){
  return `<div class="full" id="limitControl"><div class="row">
    ${number('max_concurrent_accounts','最大并发账号数',pendingLimit??saved,'required min="1" max="10" step="1"')}
    ${btn('saveLimit','保存并发上限','','primary')}</div>
    <small role="status">${pendingLimit===null?'当前上限 '+Number(saved)+' 个 · 两个平台分别应用，新任务生效':'尚未保存 · 当前上限 '+Number(saved)+' 个'}</small></div>`
}
document.addEventListener('input',e=>{
  if(e.target.name!=='max_concurrent_accounts')return
  pendingLimit=e.target.value
  $('#limitControl small').textContent='尚未保存 · 请输入 1 至 10 的整数'
})
async function saveLimit(){
  const input=$('#limitControl input'), status=$('#limitControl small')
  if(!input.reportValidity())return
  const limit=input.valueAsNumber
  status.textContent='正在保存…'
  try{
    await api('/api/settings','PUT',{max_concurrent_accounts:limit})
    const saved=await api('/api/settings')
    if(saved.max_concurrent_accounts!==limit)throw Error('服务器回读不一致，请重新保存')
    if(input.valueAsNumber===limit){
      pendingLimit=null
      status.textContent=`已保存 · 每个平台最多 ${limit} 个账号，新任务生效`
    }
    toast('并发上限已保存，新任务生效')
  }catch(err){
    status.textContent=err.message
    throw err
  }
}
async function pddPool(){
  const [{pdd},config]=await Promise.all([api('/api/sync/accounts'),api('/api/settings')])
  show('拼多多账号池',`<article id="pddPool"><div class="row">
    <b class="grow">已启用 ${pdd.enabled_accounts.length} / ${pdd.all_accounts.length} 个账号</b>
    ${btn('addAcct','＋ 新增账号','pdd','primary')}</div>
    <p>每个账号使用独立浏览器和计时器。新增账号登录后自动启用，下一轮任务生效。</p>${limitControl(config.max_concurrent_accounts)}</article>
    ${pdd.all_accounts.map(n=>{
      const enabled=pdd.enabled_accounts.includes(n),state=pdd.states[n]
      return `<article><div class="row"><b>账号 ${Number(n)} ${h(pddName(n))}</b>${tag(enabled?'已启用':'已停用',enabled?'green':'')}
        <small class="grow">${state?.has_auth?'登录信息已保存 · '+time(state.updated_at):'待登录'}</small></div>
        <p data-pdd-progress="${Number(n)}"></p><div class="row">
        ${btn('login',state?.has_auth?'重新登录':'登录','pdd:'+n)}
        ${btn('pddNote','本机备注',n)}
        ${btn('toggleAcct',enabled?'停用':'启用','pdd:'+n+':'+Number(!enabled))}
        ${n>1?btn('removeAcct','移除','pdd:'+n,'red'):''}</div></article>`
    }).join('')}${btn('sync','返回更新报价')}`)
  pddProgress(lastJobs)
}
const refreshPool=()=>$('#pddPool')?pddPool():settings('accounts')
const prefSections={
  schedule:['采集计划','sync','#087df5'],
  accounts:['平台账号','person','#5856d6'],
  workers:['并发与代理','bars','#ed8518'],
  pricing:['价格规则','tag','#21a568'],
  data:['汇率与数据','box','#66788e']
}
function openPref(id){
  for(const group of modal.querySelectorAll('[data-pref]'))group.hidden=group.dataset.pref!==id
  for(const b of modal.querySelectorAll('.pref-nav button'))b.setAttribute('aria-current',String(b.dataset.v===id))
  $('#prefTitle').textContent=prefSections[id][0]
  $('[name=prefMenu]').value=id
  $('.pref-footer').hidden=['accounts','data'].includes(id)
  $('.pref-scroll').scrollTop=0
  if(id==='data') loadUploadSettings()
}

function uploadValues(form) {
  const fields = form.elements
  return {mode:fields.mode.value,name:fields.deviceName.value.trim(),url:fields.url.value.trim(), token:fields.token.value.trim(),
          enabled:fields.enabled.checked, interval:fields.interval.valueAsNumber}
}

function showUploadState(form, state) {
  const labels={disabled:'自动上传已关闭',connected:'已连接',retrying:'正在重试',connecting:'正在连接',uploading:'正在全量上传'}
  const last=state.last_sync?new Date(state.last_sync).toLocaleString():'暂无记录'
  form.querySelector('[role=status]').textContent=[
    labels[state.state], '最近同步 '+last, state.full?'已上传 '+state.sent+' 款':state.result, state.error
  ].filter(Boolean).join(' · ')
  form.querySelector('[data-a=uploadFull]').disabled=state.mode!=='solo'||state.full||!state.configured||!!form.dataset.dirty
  form.querySelector('[type=submit]').disabled=state.full
}

async function loadUploadSettings() {
  const form=$('#uploadSettings')
  if(!form || form.dataset.loaded)return
  form.dataset.loaded='1'
  const fields=form.elements
  const status=form.querySelector('[role=status]')
  async function update(){
    if(!form.isConnected || !modal.open)return
    try {
      const state=await api('/api/publication')
      if(!form.dataset.ready){
        fields.mode.value=state.mode
        fields.deviceName.value=state.name
        fields.url.value=state.url
        fields.enabled.checked=state.enabled
        fields.interval.value=state.interval
        fields.token.placeholder=state.configured?'已保存，留空沿用':'请输入同步密钥'
        form.dataset.ready='1'
        form.querySelector('fieldset').disabled=false
      }
      showUploadState(form,state)
    } catch(e){status.textContent=e.message}
    if(form.isConnected) setTimeout(update,2500)
  }
  form.oninput=()=>{
    form.dataset.dirty='1'
    form.querySelector('[data-a=uploadFull]').disabled=true
    form.querySelector('output').textContent='修改尚未保存'
  }
  await update()
}

async function uploadAction(action, form){
  const output=form.querySelector('output')
  if(!form.reportValidity())return
  const values=uploadValues(form)
  try{
    if(action==='uploadTest'){
      output.textContent='正在测试连接…'
      const result=await post('/api/publication/test',values)
      output.textContent='连接成功 · 云端共 '+result.count+' 款模型'
    }else if(action==='uploadFull'){
      const state=await post('/api/publication/full',{})
      output.textContent=''
      showUploadState(form,state)
    }else{
      const state=await api('/api/publication','PUT',values)
      form.elements.token.value=''
      form.elements.token.placeholder=state.configured?'已保存，留空沿用':'请输入同步密钥'
      delete form.dataset.dirty
      showUploadState(form,state)
      await refreshFleet()
      output.textContent='同步设置已保存'
    }
  }catch(e){output.textContent=e.message}
}
async function settings(focus) {
  const s=await api('/api/settings')
  const accounts=await api('/api/sync/accounts')
  const stateText=st=>st?.has_auth?'已保存登录信息':'待登录'
  show('设置',`<div class="pref-layout">
    <nav class="pref-nav" aria-label="设置分类">
      ${Object.entries(prefSections).map(([id,[name,glyph,color]])=>`<button type="button" data-a="prefSection" data-v="${id}"><span style="background:${color}">${icon(glyph)}</span>${name}</button>`).join('')}
    </nav>
    <div class="pref-main">
    <div class="pref-heading"><h3 id="prefTitle"></h3>
      ${select('prefMenu',Object.fromEntries(Object.entries(prefSections).map(([id,[name]])=>[id,name])),'schedule','设置分类')}
    </div>
    <div class="pref-scroll">
    <form id="settings">
      <section data-pref="schedule">
        <h4>自动采集</h4>
        <article class="pref-list">
          ${field('schedule_time','每日更新时间',s.schedule_time,'time','required')}
          ${check('daily_edge_enabled','定时打开浏览器采集关注模型',s.daily_edge_enabled)}
          ${check('auto_sync_on_open','每天首次打开时补抓闲鱼报价',s.auto_sync_on_open)}
        </article>
        <p>按北京时间执行。首次打开时仅补抓当天尚未更新的关注模型。</p>
        <h4>随机搜索间隔</h4>
        <article class="pref-list">
          ${Object.entries(platform).map(([p,label])=>`<div class="pref-range"><span>${label}</span>
            ${['min','max'].map(bound=>{
              const key=p+'_wait_'+bound
              return `<input type="number" name="${key}" aria-label="${label}${bound==='min'?'最短':'最长'}间隔（秒）" value="${Number(s[key])}" required min="3" max="3600" step="1">`
            }).join('<small>至</small>')}<small>秒</small></div>`).join('')}
          <div class="row"><small id="intervalStatus" class="grow" role="status">可设置 3～3600 秒</small>${btn('saveIntervals','保存搜索间隔','','flat')}</div>
        </article>
        <p>每个账号独立计时，补搜也会等待。上下限相同即为固定间隔。</p>
      </section>
      <section data-pref="workers" hidden>
        <h4>任务分派</h4><article class="pref-list">
    ${choice('account_rotation_mode','账号轮换模式',{on_failure:'失败时切换',round_robin:'轮询分配',random:'随机分配',parallel:'并行采集'},s.account_rotation_mode||'on_failure')}
    ${limitControl(s.max_concurrent_accounts)}
    ${number('account_blacklist_ttl','失败冷却时间 (秒)',s.account_blacklist_ttl??300,'required min="0" max="86400" step="1"')}
    ${area('proxy_pool','代理池 · 逗号或换行分隔（如 http://127.0.0.1:7890），留空直连',s.proxy_pool||'','rows="2"')}
        </article>
      </section>
      <section data-pref="pricing" hidden>
        <h4>参考价与好价</h4><article class="pref-list">
    ${choice('default_metric','默认指标',metrics,s.default_metric)}
    ${choice('buy_threshold_mode','好价门槛',{fx_rate:'按汇率',custom:'自定义目标算'},s.buy_threshold_mode)}
    ${number('global_target_suan','全局目标算（单款优先）',s.global_target_suan)}
    ${number('low_cluster_band_pct','低价带宽 (%)',s.low_cluster_band_pct,'required min="0" step="any"')}
    ${number('low_cluster_max_k','低位样本上限',s.low_cluster_max_k,'required min="1"')}
        </article><h4>样本过滤</h4><article class="pref-list">
    ${check('bait_guard_enabled','排除孤立引流低价',s.bait_guard_enabled)}
    ${number('bait_ratio','最低价 / 次低价阈值 (0~1)',s.bait_ratio,'required min=".001" max=".999" step="any"')}
    ${area('blacklist_keywords','黑名单关键词 · 逗号或换行分隔',s.blacklist_keywords.join(', '))}
        </article>${btn('algo','查看定价规则','','flat')}
      </section>
    </form>
    <section data-pref="accounts" hidden>
  <div class="account-panel">${Object.entries(platform).map(([p,label])=>{
    const info=accounts[p]
    const all=info.all_accounts||[1]
    const enabledSet=new Set(info.enabled_accounts||[1])
    const bl=info.blacklist||{}
    const rows=all.map(n=>{
      const isEnabled=enabledSet.has(n)
      const cool=bl[n]
      const coolBadge=cool?`<span class="tag red">冷却 ${Number(cool.remaining_seconds)}s</span>${btn('clearBlacklist','解除冷却',p+':'+n)}`:''
      return `<div class="row"><b>账号 ${Number(n)}</b>${isEnabled?tag("已启用","green"):""}<small class="grow">${h(stateText(info.states?.[n]))}</small>${coolBadge}${btn('login',info.states?.[n]?.exists?'重登':'登录',p+':'+n)}${btn('toggleAcct',isEnabled?'停用':'启用',p+':'+n+':'+Number(!isEnabled),isEnabled?'flat':'')}${n>1?btn('removeAcct','移除',p+':'+n,'red'):''}</div>`
    }).join('')
    return `<div class="space"><div class="row"><b>${label}</b>${p==='pdd'?btn('pddPool','拼多多账号池'):''}<small class="grow">已启用 ${enabledSet.size} / 共 ${all.length} 个账号</small>${btn('addAcct','+ 新增账号',p)}</div>${rows}</div>`
  }).join('')}
    <p>账号变更从下一轮采集开始生效。</p>
    <details class="minor-entry space"><summary>导入登录状态（JSON）</summary>
    <form id="loginState" class="grid space">
      ${choice('platform','平台',platform,'xianyu')}
      ${number('account','账号编号','1','min="1" step="1" required')}
      <label class="full">从 JSON 文件读取（可选）<input type="file" id="loginStateFile" accept=".json,application/json"></label>
      ${area('content','粘贴登录态 JSON（支持 Playwright storage_state 或 ai-goofish-monitor 扩展导出快照）','','required rows="5"')}
      <div class="row full">${submit('导入登录态')}${btn('clearLoginState','清除所选快照','','red')}</div>
    </form></details></div>

      ${btn('guide','采集插件指南','','flat')}
    </section>
    <section data-pref="data" hidden>
      <h4>云端同步</h4>
      <form id="uploadSettings">
        <fieldset class="pref-list" disabled>
          <label class="row"><input type="checkbox" name="enabled">自动上传</label>
          <label>采集模式${select('mode',{solo:'独立采集',worker:'云端采集',primary:'云端采集（可定时发起）'},'solo','采集模式')}</label>
          <label>设备名称<input name="deviceName" required maxlength="40" placeholder="例如 工作室电脑"></label>
          <label>上传网点<input type="url" name="url" placeholder="https://prices.example.com" autocomplete="off"></label>
          <label>同步密钥<input type="password" name="token" autocomplete="new-password"></label>
          <label>同步间隔（秒）<input type="number" name="interval" required min="1" max="86400" step="1"></label>
          <div class="row">${btn('uploadTest','测试连接')}${btn('uploadFull','全量同步')}<button type="submit" class="primary">保存同步设置</button></div>
        </fieldset>
        <p>各端使用同一网点和密钥。云端分派任务、汇总报价并更新网站，任一在线采集端均可发起任务。定时发起只需在一台设备上启用。</p>
        <p role="status">正在获取连接状态…</p><output></output>
      </form>
      <article><h3>汇率管理</h3>
        <div class="row"><b id="prefRate" class="grow">100 日元 ≈ ${fixed(overview?.fx?.suan_rate)} 元</b>${btn('refresh','刷新汇率','','flat')}</div>
<form id="fx" class="row">
    ${number('suan_rate','手动汇率（元 / 100 日元）',s.manual_fx_rate?Number((s.manual_fx_rate*100).toFixed(5)):'','required min=".001" step="any"')}
    ${submit('应用覆盖')}${btn('clearFx','清除覆盖')}</form></article>

      ${quoteTransfer()}
      <article><h3>演示数据</h3><p>模拟报价参与统计，清空时仅删除演示样本。</p>
  ${btn('load','加载 30 天演示数据')} ${btn('clear','清空演示数据','','red')}</article>
    </section>
    </div>
    <div class="pref-footer">
      <button form="settings" value="all" type="submit">保存并全量重新聚合</button>
      <button form="settings" class="primary" type="submit">保存设置</button>
    </div>
    </div>
  </div>`)
  $('[name=prefMenu]').onchange=e=>openPref(e.target.value)
  $('#settings').addEventListener('invalid',e=>{
    const group=e.target.closest('[data-pref]')
    if(group?.hidden&&!$('#settings').querySelector('[data-pref]:not([hidden]) :invalid'))openPref(group.dataset.pref)
  },true)
  openPref(focus==='override'?'data':focus==='accounts'?'accounts':'schedule')
  if(focus==='override')$('#fx input').focus()
}
let fleetState={}
const openFailedPanels=new Set()
const failedFilters=new Map()
const failedDataStore=new Map()
const failedKindNames={error:'执行失败',no_raw:'无结果',filtered:'全部被过滤'}
document.addEventListener('toggle',e=>{
  const el=e.target
  if(el?.matches?.('details.failed-kits')){
    const id=el.dataset.failedPanel
    if(!id)return
    if(el.open)openFailedPanels.add(id)
    else openFailedPanels.delete(id)
  }
},true)
function failedKitsPanel(panelId, items) {
  if(!Array.isArray(items)||!items.length)return ''
  failedDataStore.set(panelId,items)
  const counts={error:0,no_raw:0,filtered:0}
  for(const item of items)counts[item.kind]=(counts[item.kind]||0)+1
  const current=failedFilters.get(panelId)||'all'
  const shown=current==='all'?items:items.filter(x=>x.kind===current)
  const isOpen=openFailedPanels.has(panelId)
  const pill=(k,label,n)=>`<button type="button" class="pill ${current===k?'active':''}" data-a="failedFilter" data-v="${h(panelId+':'+k)}">${label} ${n}</button>`
  const body=shown.map(item=>{
    const pName=platform[item.platform]||item.platform||''
    const title=h(item.name_zh||item.slug||('模型 '+item.kit_id))
    const code=item.code?` <small>${h(item.code)}</small>`:''
    const nameEl=item.kit_id!=null
      ?`<button type="button" class="link-btn" data-a="detail" data-v="${h(item.kit_id)}">${title}${code}</button>`
      :`<b>${title}${code}</b>`
    const kind=item.kind||'filtered'
    const kw=Array.isArray(item.keywords)&&item.keywords.length?`<small class="failed-kw">搜索词：${h(item.keywords.join(' / '))}</small>`:''
    return `<div class="failed-row"><span class="failed-plat">${h(pName)}</span>${nameEl}<span class="failed-badge kind-${h(kind)}">${h(failedKindNames[kind]||kind)}</span><span class="failed-reason">${h(item.reason||'')}</span>${kw}</div>`
  }).join('')
  return `<details class="failed-kits" data-failed-panel="${h(panelId)}"${isOpen?' open':''}>
    <summary>失败 / 无报价模型（共 ${items.length} 款 · 执行失败 ${counts.error} · 无结果 ${counts.no_raw} · 全部被过滤 ${counts.filtered}）</summary>
    <div class="failed-toolbar"><div class="row">${pill('all','全部',items.length)}${counts.error?pill('error','执行失败',counts.error):''}${counts.no_raw?pill('no_raw','无结果',counts.no_raw):''}${counts.filtered?pill('filtered','全部被过滤',counts.filtered):''}</div>
    ${btn('copyFailed','复制列表',panelId)}</div>
    <div class="failed-list">${body||'<small>当前筛选下暂无模型</small>'}</div></details>`
}
function fleetPanel(state) {
  const peers=state.peers||[]
  const online=peers.filter(p=>p.online)
  const run=state.run
  const activeRun=run&&['running','paused'].includes(run.state)
  const controls=activeRun
    ?btn(run.state==='paused'?'fleetResume':'fleetPause',run.state==='paused'?'继续':'暂停',run.id)+btn('fleetCancel','取消任务',run.id,'red'):''
  const title=run?'云端总进度 · '+(statusNames[run.state]||run.state):'云端调度'
  const groups=state.groups||[]
  const rows=peers.map(peer=>{
    const stats=Object.entries(platform).map(([key,label])=>{
      const items=groups.filter(g=>g.node===peer.node&&g.platform===key)
      if(!items.length)return ''
      const count=s=>items.find(g=>g.state===s)?.n||0
      const done=count('done')
      const total=items.reduce((n,g)=>n+g.n,0)
      const raw=items.reduce((n,g)=>n+g.raw,0)
      const valid=items.reduce((n,g)=>n+g.valid,0)
      const hasPriced=items.some(g=>g.priced!=null)
      const priced=items.filter(g=>g.state==='done').reduce((n,g)=>n+(g.priced||0),0)
      const phase=items.find(g=>['running','paused','waiting_human'].includes(g.state))
      return label+' '+done+'/'+total+(hasPriced?' · 有效模型 '+priced:'')+' · 原始 '+raw+' · 有效 '+valid+' · 过滤 '+(raw-valid)+
        (phase?' · '+statusNames[phase.state]:'')+(count('failed')?' · 失败 '+count('failed'):'')
    }).filter(Boolean)
    return `<div class="row worker"><b>${h(peer.name)} · 采集端</b>
      <small>${peer.online?'在线':'离线'} · ${h(peer.node.slice(0,6))}</small>
      <span class="grow">${h(stats.join('　')||'等待分派')}</span></div>`
  }).join('')
  const failedList=Array.isArray(state.failed_kits)?state.failed_kits:[]
  const failedCount=Array.isArray(state.failed_kits)?failedList.length:(state.failed??0)
  const pricedText=state.priced_kits!=null?state.priced_kits:'—'
  return `<article><div class="row"><h3 class="grow">${h(title)}</h3><small>${online.length} 台在线</small>${controls}</div>
    ${state.error?'<p class="red">'+h(state.error)+'</p>':''}
    ${run?`<div class="row"><progress max="${state.total}" value="${state.done+state.failed}"></progress>
    <b>已完成 ${state.done} / ${state.total}</b><small>有效模型 ${pricedText} · 无报价/失败 ${failedCount} · 待分派 ${state.queued} · 执行失败 ${state.failed} · 云端已汇总 ${state.done}</small></div>`:''}
    ${rows}
    ${failedKitsPanel('fleet',failedList)}</article>`
}
async function refreshFleet(){
  try {
    fleetState=await api('/api/fleet')
    const panel=$('#fleet')
    panel.hidden=!fleetState.enabled||fleetState.mode==='solo'
    if(!panel.hidden){
      const html=fleetPanel(fleetState)
      if(panel.innerHTML!==html)panel.innerHTML=html
    }
  }catch(e){$('#fleet').textContent='云端调度状态暂不可用'}
}

async function sync() {
  await refreshFleet()
  const accounts=await api('/api/sync/accounts')
  const occupied=Object.fromEntries(lastJobs.filter(j=>active(j)&&j.scope.workers).map(j=>[j.current_platform,statusNames[j.status]]))
  const bothBusy=accounts.xianyu.busy&&accounts.pdd.busy
  const unpricedCount=Math.max(0,(overview?.total_kits??0)-(overview?.priced_kits??0))
  const defaultScope=overview?.watchlist_count?'watchlist':'missing_today'
  show('手动更新与独立抓价',`<article><div class="row"><h3 class="grow">闲鱼 / 拼多多独立自动抓价</h3>${btn('pddPool','拼多多账号池 · '+accounts.pdd.enabled_accounts.length+'/'+accounts.pdd.all_accounts.length)}</div>
    <p>勾选两个平台可同时采集。每个账号独立使用 Chrome，遇到验证时仅该账号等待。可在设置中添加账号。两个平台按设置中的随机搜索间隔独立等待，补搜同样限速。拼多多遇忙或连续三次无结果时暂停该账号。服务器限流时整个平台暂停。</p>
    <form id="auto" class="row">
    ${fleetState.mode!=='solo'&&fleetState.enabled?'<b>由云端分派</b>':''}
    ${select('scope',{
      watchlist:`关注清单 (当前 ${overview?.watchlist_count??0} 款)`,
      missing_today:'今日未抓价（断点续抓）',
      unpriced:`暂无报价 (当前 ${unpricedCount} 款)`,
      RG:`RG 全部 (${overview?.grade_counts?.RG??0} 款)`,
      MG:`MG 全部 (${overview?.grade_counts?.MG??0} 款)`,
      PG:`PG 全部 (${overview?.grade_counts?.PG??0} 款)`,
      regular:`通贩模型 (${overview?.edition_counts?.regular??0} 款)`,
      pb_limited:`PB网限 (${overview?.edition_counts?.pb_limited??0} 款)`,
      all:`全部模型 (${overview?.total_kits??0} 款)`,
    },defaultScope,'抓价范围')}
    ${Object.entries(platform).map(([p,label])=>`<label class="row"><input type="checkbox" name="${p}" ${accounts[p].busy&&(!fleetState.enabled||fleetState.mode==='solo')?'disabled':p==='xianyu'||accounts.xianyu.busy?'checked':''}>${label} · ${accounts[p].busy?(occupied[p]||'已有任务'):`${(accounts[p].enabled_accounts||[1]).length} 个启用账号`}</label>`).join('')}
    ${bothBusy&&(!fleetState.enabled||fleetState.mode==='solo')?btn('close','返回总控','', 'primary'):submit('开始自动抓价')}
    ${!accounts.xianyu.busy?btn('login','登录闲鱼','xianyu'):''}${!accounts.pdd.busy?btn('login','登录拼多多','pdd'):''}</form></article>
    <article class="row">${btn('trigger','刷新实时汇率','fx_only')}${btn('trigger','执行每日定时流程','daily_all')}</article>
    ${quoteTransfer()}
    <article><h3>最近同步任务</h3><div id="history"></div></article>`)
  return poll()
}
const statusNames={paused:'已暂停',pending:'等待中',running:'运行中',waiting_human:'等待人工处理',completed:'已完成',cancelled:'已取消',failed:'失败'}
const jobNames={auto:'自动抓价',edge_login:'账号登录绑定',fx_only:'刷新汇率',edge_playwright:'浏览器巡检',pdd_ddk:'多多进宝',daily_schedule:'每日更新'}
const active=j=>['pending','running','waiting_human','paused'].includes(j.status)
const waiting=j=>j.status==='waiting_human'
const jobActions=j=>{
  if(!active(j))return !j.scope.fleet&&j.scope.plan&&!j.scope.continued&&(j.message==='服务重启'||j.status==='failed')?btn('resume','从断点续采',j.id,'primary'):''
  let controls=''
  if(j.status==='paused'){
    const left=Math.ceil((j.scope.until||0)-Date.now()/1000)
    controls=left>0?`<small>冷却剩余 ${Math.ceil(left/60)} 分钟</small>`:btn('resume','继续',j.id,'primary')
  }
  else if(waiting(j)&&!j.scope.workers)controls=btn('resume',j.job_type==='edge_login'?'我已完成登录':'验证完成',j.id,'primary')
  else if(j.scope.workers)controls=btn('pause','暂停',j.id)
  return controls+btn('cancel','取消任务',j.id)
}
const progress=j=>`${Number(j.processed_items)} / ${Number(j.total_items)}`
const jobLabel=j=>{
  const p=platform[j.current_platform||j.scope.platform||j.scope.platforms?.[0]]
  return h(p?(p+(j.job_type==='edge_login'?' · 登录账号 '+j.scope.account:'采集')):jobNames[j.job_type]||j.job_type)+' · '+h(statusNames[j.status])
}
function pace(j) {
  const elapsed=j.scope.elapsed??(((j.finished_at?Date.parse(j.finished_at):Date.now())-Date.parse(j.started_at))/1000)
  const rate=elapsed>0?j.processed_items*60/elapsed:0
  return {rate,eta:j.status==='running'&&rate?(j.total_items-j.processed_items)/rate:null}
}
function forecast(jobs) {
  const speeds=jobs.map(pace)
  const rate=speeds.reduce((sum,x)=>sum+x.rate,0)
  const eta=speeds.some(x=>x.eta==null)?null:Math.ceil(Math.max(...speeds.map(x=>x.eta)))
  const speed=rate>0?rate.toFixed(1)+' 款/分钟':'待估算'
  if(jobs.length===1&&!active(jobs[0]))return '平均速度 '+speed
  const remaining=jobs.some(j=>j.status==='paused')?'暂停中':jobs.some(waiting)?'等待验证':eta==null?'待估算':eta>=60?Math.floor(eta/60)+' 小时 '+eta%60+' 分钟':eta+' 分钟'
  return `平均速度 ${speed} · 预计剩余 ${remaining}`
}
const workerRows=j=>(j.scope.workers||[]).map(w=>{
  const left=Math.ceil((w.until||0)-Date.now()/1000)
  const state={auto_cooling:(w.prompt||'账号冷却')+' · '+(left>0?'剩余 '+Math.ceil(left/60)+' 分钟':'冷却结束')+' · 自动继续',recovering:j.status==='paused'?'已暂停':'自动重启 · 剩余 '+Math.max(0,left)+' 秒 · 第 '+w.recovery_attempt+'/3 次',spacing:j.status==='paused'?'已暂停':'下次搜索 · '+Math.max(0,left)+' 秒',cooling:(w.prompt||'冷却中')+(left>0?' · 剩余 '+Math.ceil(left/60)+' 分钟':' · 可继续'),starting:j.status==='paused'?'未启动':'启动中',running:'正在采集',verify:'等待验证',done:'完成',idle:'等待分派',rotated:'已切换账号',failed:'异常'}[w.state]
  const label=j.scope.source==='edge_playwright'?'账号 '+w.account:'API'
  return `<div class="row worker"><b>${label}${j.current_platform==='pdd'?' '+h(pddName(w.account)):''}</b><small>已搜索 ${w.done} · 原始报价 ${w.quotes}${j.scope.fleet?' · 云端核算':' · 有效报价 '+w.valid+' · 过滤数量 '+w.filtered}</small>
    <span class="grow">${h(w.state==='failed'||w.state==='rotated'?w.error:j.status==='paused'&&w.state==='idle'?'已暂停':state)} ${h(w.name)}${w.kit&&w.keyword?' · 第 '+Number(w.level)+' 轮 · '+h(w.keyword):''}</span>
    ${w.state==='cooling'&&left<=0&&active(j)&&j.status!=='paused'?btn('verified','继续账号 '+w.account,j.id+':'+w.account,'primary'):''}
    ${w.state==='verify'&&active(j)?btn('verified','账号 '+w.account+' 已完成验证',j.id+':'+w.account,'primary'):''}</div>`
}).join('')
const lastProcessed=new Map()
let lastJobs=[],pollTimer,pollId=0
async function poll() {
  clearTimeout(pollTimer)
  const id=++pollId
  try {
    const jobs=await api('/api/sync/jobs')
    if(id!==pollId)return
    const current=jobs.filter(active)
    const collecting=current.filter(j=>j.scope.workers)
    const sum=fn=>collecting.reduce((n,j)=>n+Number(fn(j)||0),0)

    const latest=jobs.find(j=>!active(j)&&j.scope.valid!=null)
    const collectFailed=(list)=>{
      const seen=new Set(),out=[]
      for(const j of list){
        for(const item of (j.scope.failed_kits||[])){
          const key=(item.platform||'')+':'+(item.slug||item.kit_id||item.name_zh)
          if(seen.has(key))continue
          seen.add(key);out.push(item)
        }
      }
      return out
    }
    const summaryFailed=collecting.length?collectFailed(collecting):(latest?.scope.failed_kits||[])
    const hasPricedMeta=collecting.length?collecting.some(j=>j.scope.priced_kits!=null):latest?.scope.priced_kits!=null
    const pricedTotal=collecting.length?sum(j=>j.scope.priced_kits):latest?.scope.priced_kits
    const summary=collecting.length?[
      {label:'已搜索',value:sum(j=>j.processed_items)+' / '+sum(j=>j.total_items),cls:''},
      {label:'有效模型',value:hasPricedMeta?pricedTotal:'—',cls:'stat-ok'},
      {label:'无报价/失败',value:hasPricedMeta?summaryFailed.length:'—',cls:summaryFailed.length?'stat-warn':''},
      {label:'原始报价',value:sum(j=>j.scope.quotes),cls:''},
      {label:'有效报价',value:sum(j=>j.scope.valid),cls:'stat-ok'},
      {label:'过滤数量',value:sum(j=>j.scope.filtered),cls:''},
    ]:latest?[
      {label:'已搜索',value:progress(latest),cls:''},
      {label:'有效模型',value:hasPricedMeta?pricedTotal:'—',cls:'stat-ok'},
      {label:'无报价/失败',value:hasPricedMeta?summaryFailed.length:'—',cls:summaryFailed.length?'stat-warn':''},
      {label:'原始报价',value:latest.scope.quotes,cls:''},
      {label:'有效报价',value:latest.scope.valid,cls:'stat-ok'},
      {label:'过滤数量',value:latest.scope.filtered,cls:''},
    ]:null
    const totals=summary&&!(fleetState.enabled&&fleetState.mode!=='solo')?`<div class="row totals"><b>${collecting.length?'采集总控':'最近一次 · '+jobLabel(latest)}</b>
      <strong>${collecting.length?forecast(collecting):forecast([latest])+' · '+time(latest.finished_at)}</strong>
      <div class="sync-stats">${summary.map(s=>
        `<div class="${s.cls}"><small>${s.label}</small><strong>${s.value}</strong></div>`).join('')}</div>
      ${failedKitsPanel('totals',summaryFailed)}</div>`:''
    $('#jobs').innerHTML=totals+current.map(j=>`<article class="job ${waiting(j)?'wait':''}">
      <div class="row"><b>${jobLabel(j)}</b><progress value="${Number(j.processed_items)}" max="${Number(j.total_items)||1}"></progress>
      ${progress(j)}${j.scope.workers?`<small>${forecast([j])}</small>`:''}<span class="grow">${h(j.message)}</span>${jobActions(j)}</div>${workerRows(j)}${failedKitsPanel('job:'+j.id,j.scope.failed_kits||[])}</article>`).join('')
    if($('#history'))$('#history').innerHTML=table(['任务 / 状态','进度','消息','开始 / 结束','操作'],jobs.map(j=>{
      const jFailed=Array.isArray(j.scope.failed_kits)?j.scope.failed_kits:[]
      const meta=j.scope.priced_kits!=null?`<small>有效模型 ${j.scope.priced_kits} · 未抓到 ${jFailed.length}</small><br>`:''
      return `<tr>
      <td>${jobLabel(j)}</td><td>${progress(j)}<small>${h(j.current_kit_name)} ${h(platform[j.current_platform])}</small></td><td>${j.scope.workers?`<strong>${forecast([j])}</strong><br>`:''}${meta}${h(j.message?.replaceAll('Edge','Chrome'))}${failedKitsPanel('hist:'+j.id,jFailed)}</td><td>${time(j.started_at)}<small>${time(j.finished_at)}</small></td><td>${jobActions(j)}${active(j)?workerRows(j):''}</td></tr>`
    }))
    const done=jobs.filter(j=>!active(j)&&lastJobs.some(old=>old.id===j.id&&active(old)))
    lastJobs=jobs
    pddProgress(jobs)
    const advanced=current.some(j=>j.processed_items>(lastProcessed.get(j.id)??0))
    if(advanced||done.length)await reloadData()
    lastProcessed.clear()
    for(const j of current)lastProcessed.set(j.id,j.processed_items)
    if(done.length) {
      toast(jobLabel(done[0])+' '+done[0].message,done[0].status==='failed')
    }
  } finally {
    if(id===pollId)pollTimer=setTimeout(()=>poll().catch(fail),lastJobs.some(active)?1500:15000)
  }
}
const auto=(scope,platforms=['xianyu'],message)=>trigger({mode:'auto',platforms,...scope},message)
async function trigger(data,message='同步任务已创建',loginPlatform='xianyu',account='1') {
  const job=data?await post('/api/sync/trigger',data):await post('/api/sync/open-login?platform='+encodeURIComponent(loginPlatform)+'&account='+encodeURIComponent(account))
  if(job.fleet){
    drawer.close()
    modal.close()
    await refreshFleet()
    return toast('云端已创建任务')
  }
  lastJobs.unshift(job)
  drawer.close()
  modal.close()
  toast([message,...(job.skipped||[])].join(' · '))
  await poll()
}


function download() {
  const csv='\uFEFFkit_code,platform,title,price_cny,seller_name,item_url\r\nMG-GP01,xianyu,MG 试作一号机 全新未拼,125,示例卖家,\r\n'
  const a=document.createElement('a')
  a.href=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'}))
  a.download='报价模板.csv'
  a.click()
  setTimeout(()=>URL.revokeObjectURL(a.href),1000)
  toast('已生成模板，请替换示例报价')
}
function intervalValues(form){
  const values={}
  for(const [p,label] of Object.entries(platform)){
    const min=form.elements[p+'_wait_min'],max=form.elements[p+'_wait_max']
    if(!min.reportValidity()||!max.reportValidity())return
    if(min.valueAsNumber>max.valueAsNumber){
      openPref('schedule')
      min.focus()
      $('#intervalStatus').textContent=label+'最短间隔不能大于最长间隔'
      return
    }
    values[min.name]=min.valueAsNumber
    values[max.name]=max.valueAsNumber
  }
  return values
}
function cloudAuth(register=false) {
  show(register?'注册账户':'登录账户',`<form class="grid" id="cloudAuth" data-register="${register}">
    ${field('name','用户名','','text','required minlength="3" maxlength="32" autocomplete="username"')}
    ${field('password','密码','','password',`required minlength="10" maxlength="128" autocomplete="${register?'new-password':'current-password'}"`)}
    <div class="row full">${submit(register?'注册':'登录')}${btn('cloudAuthSwitch',register?'已有账户，去登录':'创建新账户',String(!register),'flat')}</div>
  </form>`)
}
async function action(a,v,b) {
  switch(a) {
    case 'fleetPause':case 'fleetResume':case 'fleetCancel':{
      const action=a.slice(5).toLowerCase()
      if(action==='cancel'&&!confirm('取消云端任务并停止所有设备上的对应采集？'))return
      const state=await post('/api/fleet/'+action,{id:Number(v)})
      $('#fleet').innerHTML=fleetPanel({...fleetState,...state})
      return
    }
    case 'failedFilter':{
      const idx=v.lastIndexOf(':')
      if(idx<=0)return
      const panelId=v.slice(0,idx), kind=v.slice(idx+1)
      failedFilters.set(panelId,kind)
      openFailedPanels.add(panelId)
      if(panelId==='fleet')$('#fleet').innerHTML=fleetPanel(fleetState)
      else await poll()
      return
    }
    case 'copyFailed':{
      const items=failedDataStore.get(v)||[]
      const current=failedFilters.get(v)||'all'
      const shown=current==='all'?items:items.filter(x=>x.kind===current)
      const text=shown.map(item=>[
        platform[item.platform]||item.platform||'',
        item.code||'',
        item.name_zh||item.slug||'',
        failedKindNames[item.kind]||item.kind||'',
        item.reason||'',
        Array.isArray(item.keywords)?item.keywords.join(' / '):'',
      ].join('\t')).join('\n')
      try{
        await navigator.clipboard.writeText(text)
        toast(`已复制 ${shown.length} 条未抓到报价模型`)
      }catch(e){
        toast('复制失败，请手动选中复制',true)
      }
      return
    }
    case 'cloudAccount':
      if(!overview?.account)return cloudAuth()
      return show('我的账户',`<p>${h(overview.account)}</p><div class="row">${btn('cloudLogout','退出登录','','primary')}</div>`)
    case 'cloudAuthSwitch':return cloudAuth(v==='true')
    case 'cloudLogout':
      await post('/api/logout',{})
      query.watchlist_only=false
      modal.close()
      return reloadData()
    case 'layout':layout=v;localStorage.kitLayout=v;return render()
    case 'filters':{const f=$('#filters');f.hidden=!f.hidden;b.setAttribute('aria-expanded',String(!f.hidden));return}
    case 'close':return b.closest('dialog').close()
    case 'theme':{
      const light=localStorage.theme==='dark'
      localStorage.theme=light?'light':'dark'
      theme(light)
      if(drawer.open&&trendData)draw()
      return toast(light?'已切换浅色主题':'已切换深色主题')
    }
    case 'grade':case 'edition_type':case 'metric':case 'platform':query[a]=v;return list()
    case 'toggle':if(cloudMode&&v==='watchlist_only'&&!overview?.account)return cloudAuth();query[v]=!query[v];return list()
    case 'preset':{
      if(v==='all')Object.assign(query,{buy_only:false,watchlist_only:false,priced_only:false})
      else if(v==='priced'){
        const on=!(query.priced_only&&!query.buy_only&&!query.watchlist_only)
        Object.assign(query,{buy_only:false,watchlist_only:false,priced_only:on})
      }else if(v==='deals'){
        const on=!(query.buy_only&&!query.watchlist_only&&!query.priced_only)
        Object.assign(query,{buy_only:on,watchlist_only:false,priced_only:false})
      }else if(v==='watched'){
        if(cloudMode&&!overview?.account)return cloudAuth()
        const on=!query.watchlist_only
        Object.assign(query,{buy_only:false,watchlist_only:on,priced_only:false})
      }
      return list()
    }
    case 'page':page=Number(v);render();return $('#board').scrollIntoView()
    case 'star':{
      const old=drawer.open?kit:kits.find(k=>k.id===+v)
      if(cloudMode){
        if(!overview?.account)return cloudAuth()
        const saved=await api('/api/watch','PUT',{slug:old.slug,enabled:!old.is_watchlist})
        if(drawer.open&&kit.id===old.id){kit.is_watchlist=saved.enabled;detailHeader()}
        await refresh()
        return toast(saved.enabled?'已加入关注清单':'已取消关注')
      }
      const saved=await api(`/api/kits/${v}`,'PATCH',{is_watchlist:!old.is_watchlist})
      if(drawer.open&&kit.id===saved.id){kit.is_watchlist=saved.is_watchlist;detailHeader()}
      await refresh()
      return toast(saved.is_watchlist?'已加入关注清单':'已取消关注')
    }
    case 'refresh':{
      toast('正在获取汇率…')
      const fx=await post('/api/fx/refresh')
      await refresh()
      if($('#prefRate'))$('#prefRate').textContent='100 日元 ≈ '+fixed(fx.suan_rate)+' 元'
      return toast(fx.source==='manual'?'当前使用手动覆盖':fx.source==='fallback'?'实时汇率不可用，使用默认值':'当前汇率 '+fixed(fx.suan_rate)+' 算')
    }
    case 'algo':return algoInfo()
    case 'guide':return guide()
    case 'copy':await navigator.clipboard.writeText(extensionPath());return toast('插件路径已复制')
    case 'new':return edit()
    case 'edit':return edit(kit)
    case 'delete':
      if(!confirm('删除该模型及全部历史报价？此操作无法撤销。'))return
      await api(`/api/kits/${v}`,'DELETE')
      modal.close();drawer.close();await refresh();return toast('模型已删除')
    case 'settings':case 'override':return settings(v||a)
    case 'clearFx':
      await post('/api/fx/override',{clear:true})
      $('#fx').reset();$('#fx input').value=''
      await refresh();return toast('已清除覆盖')
    case 'load':case 'clear':{
      const load=a==='load'
      toast(load?'正在生成 30 天模拟报价…':'正在清理演示样本…')
      await post(load?'/api/demo/load':'/api/demo/clear')
      modal.close()
      await refresh()
      return toast(load?'已加载模拟报价，可在设置中清空':'已清空演示数据')
    }
    case 'detail':return detail(v)
    case 'dual':{
      const [p,enabled]=v.split(':')
      const a=await post('/api/sync/accounts/'+p+'?second='+enabled)
      b.dataset.v=p+':'+Number(!a[p].second)
      b.classList.toggle('active',a[p].second)
      b.textContent=a[p].second?'双账号已启用':'启用双账号'
      return toast('下次采集使用'+(a[p].second?'两个账号':'账号 1'))
    }
    case 'prefSection':return openPref(v)
    case 'saveIntervals':{
      const vals=intervalValues(b.form)
      if(!vals)return
      const status=$('#intervalStatus')
      status.textContent='正在保存…'
      try{
        await api('/api/settings','PUT',vals)
        const saved=await api('/api/settings')
        if(Object.keys(vals).some(k=>vals[k]!==saved[k]))throw Error('间隔未保存，请重试')
        status.textContent='已保存 · 下一次生成倒计时起生效'
      }catch(err){status.textContent=err.message;throw err}
      return
    }
    case 'saveLimit':return saveLimit()
    case 'pddPool':return pddPool()
    case 'pddNote':{
      const note=prompt('本机备注（最多 20 字）',pddName(v))
      if(note===null)return
      localStorage.setItem('pddNote.'+v,Array.from(note.trim()).slice(0,20).join(''))
      return pddPool()
    }
    case 'addAcct':{
      const res=await post('/api/sync/account-pool',{platform:v,action:'add'})
      await refreshPool()
      return toast(`已新增${platform[v]}账号 ${res.account}，请登录或导入登录态`)
    }
    case 'toggleAcct':{
      const [p,acct,on]=v.split(':')
      const enabled=on==='1'
      await post('/api/sync/account-pool',{platform:p,action:'toggle',account:Number(acct),enabled})
      await refreshPool()
      return toast(`${platform[p]}账号 ${acct} 已${enabled?'启用':'停用'}`)
    }
    case 'removeAcct':{
      const [p,acct]=v.split(':')
      if(!confirm(`移除${platform[p]}账号 ${acct} 及其登录态快照？`))return
      await post('/api/sync/account-pool',{platform:p,action:'remove',account:Number(acct)})
      if(p==='pdd')localStorage.removeItem('pddNote.'+acct)
      await refreshPool()
      return toast(`已移除${platform[p]}账号 ${acct}`)
    }
    case 'clearBlacklist':{
      const [p,acct]=v.split(':')
      await post('/api/sync/account-pool',{platform:p,action:'clear_blacklist',account:acct?Number(acct):null})
      await settings('accounts')
      return toast(`已解除${platform[p]}${acct?'账号 '+acct:'全部账号'}冷却`)
    }
    case 'login':{
      const [target,account='1']=(v||'xianyu').split(':')
      const label=target==='pdd'?'拼多多（手机版）':'闲鱼'
      return trigger(null,`请在弹出的 Chrome 中登录${label}账号 ${account}`,target,account)
    }
    case 'clearLoginState':{
      const form=$('#loginState')
      if(!form)return
      const p=form.elements.platform.value,acct=form.elements.account.value
      await api('/api/sync/login-state'+'?platform='+encodeURIComponent(p)+'&account='+encodeURIComponent(acct),'DELETE')
      await settings('accounts')
      return toast(`已清除${platform[p]}账号 ${acct} 的登录态快照`)
    }
    case 'autoWatch':return auto({scope:'watchlist'},['xianyu'],'已开始自动抓取关注清单闲鱼价格')
    case 'autoOne':return auto({scope:'kit_ids',kit_ids:[Number(v)]},['xianyu'],'已开始抓取该款闲鱼价格')
    case 'autoPddOne':return auto({scope:'kit_ids',kit_ids:[Number(v)]},['pdd'],'已开始抓取该款拼多多价格')
    case 'autoPage':{
      const rows=visibleKits(), kit_ids=rows.slice(0,20).map(k=>k.id)
      if(!kit_ids.length)throw Error('当前页没有可抓价的模型')
      return auto({scope:'kit_ids',kit_ids},['xianyu'],
        `已加入闲鱼抓价队列：本页${rows.length>20?'前 ':''}${kit_ids.length} 款`)
    }
    case 'entryMode':
      $('#manual').style.display=v==='manual'?'':'none'
      $('#pastePanel').hidden=v==='manual'
      b.parentElement.querySelectorAll('button').forEach(el=>el.classList.toggle('active',el===b))
      return
    case 'days':view.days=v;return draw()
    case 'unit':case 'measure':view[a]=v;return draw()
    case 'tab':view.tab=v;return renderAudit()
    case 'expandSample':{
      const button=$('#audit button[data-a="expandSample"][data-v="'+Number(v)+'"]')
      const title=button.parentElement.querySelector('.sample-title')
      const expanded=title.classList.toggle('expanded')
      title.innerHTML=sampleTitle(samples[view.tab].find(row=>row.id===Number(v)),expanded)
      button.textContent=expanded?'收起标题':'展开标题'
      button.setAttribute('aria-expanded',String(expanded))
      return
    }
    case 'removeSample':{
      const sample=samples[view.tab].find(r=>r.id===Number(v))
      if(!sample||!confirm(`删除这条报价样本？\n${platform[sample.platform]} · ${money(sample.price_cny)} · ${(sample.title||'').slice(0,48)}\n删除后将重新计算当天报价，无法撤销。`))return
      await api(`/api/kits/${kit.id}/samples/${sample.id}`,'DELETE')
      if(samples.valid.length+samples.filtered.length===1)view.date=''
      await reloadData()
      return toast('样本已删除，报价已重算')
    }
    case 'rebuild':await post(`/api/kits/${kit.id}/reaggregate`);await reloadData();return toast('已重新聚合')
    case 'sync':return sync()
    case 'csv':return download()
    case 'trigger':return trigger({mode:v,scope:v==='daily_all'?'watchlist':'all'})
    case 'pause':case 'verified':case 'resume':case 'cancel':{
      const [id,account]=v.split(':')
      await post('/api/sync/jobs/'+encodeURIComponent(id)+'/'+(a==='verified'?'resume?account='+account:a))
      toast({pause:'已停止分派新模型',resume:'已请求继续',verified:'已请求继续该账号',cancel:'已取消该任务'}[a])
      return poll()
    }
  }
}
const words=str=>str.split(/[,，\n]/).map(t=>t.trim()).filter(Boolean)
async function save(form,button) {
  if(form.id==='uploadSettings')return uploadAction('save',form)
  if(form.id==='cloudAuth'){
    await post(form.dataset.register==='true'?'/api/register':'/api/login',Object.fromEntries(new FormData(form)))
    modal.close()
    await reloadData()
    return toast('已登录')
  }
  const raw=new FormData(form),data=Object.fromEntries(raw)
  for(const el of form.elements) {
    if(el.type==='checkbox')data[el.name]=el.checked
    if(el.type==='number')data[el.name]=el.value===''?null:el.valueAsNumber
  }
  switch(form.id) {
    case 'kit':{
      try {data.match_tokens=JSON.parse(data.match_tokens||'[]')}
      catch {throw Error('请使用正确的 JSON 数组填写匹配词')}
      data.exclude_tokens=words(data.exclude_tokens)
      const id=form.dataset.id
      if(id)await api(`/api/kits/${id}`,'PATCH',data)
      else await post('/api/kits',data)
      modal.close()
      await refresh()
      if(id&&drawer.open)await detail(id)
      return toast('模型已保存')
    }
    case 'manual':case 'paste':{
      data.kit_id=kit.id
      const res=await post(form.id==='manual'?'/api/ingest/manual':'/api/ingest/text',data)
      form.reset()
      Object.assign(view,{source:'all',date:'',tab:res.valid_count?'valid':'filtered'})
      await reloadData()
      return toast(`已录入 ${res.imported??1} 条 · 聚合后有效 ${res.valid_count} 条，过滤 ${res.filtered_count} 条`)
    }
    case 'auto':{
      const platforms=Object.keys(platform).filter(p=>data[p])
      if(!platforms.length)throw Error('请至少选择一个平台')
      const scope=grades[data.scope]?{scope:'grade',grade:data.scope}:{scope:data.scope}
      return auto(scope,platforms)
    }
    case 'exportQuotes':{
      const res=await fetch('/api/ingest/export?'+new URLSearchParams(raw))
      if(!res.ok)throw Error((await res.json()).detail||'导出失败')
      const a=document.createElement('a')
      a.href=URL.createObjectURL(await res.blob())
      a.download=res.headers.get('content-disposition')?.match(/filename="([^"]+)"/)?.[1]||'报价.'+data.format
      a.click()
      setTimeout(()=>URL.revokeObjectURL(a.href),30000)
      form.closest('article').querySelector('[role=status]').textContent='已导出 '+res.headers.get('X-Quote-Count')+' 条报价'
      return
    }
    case 'upload':{
      const result=await post('/api/ingest/batch',raw)
      form.reset()
      await refresh()
      const message=`导入 ${result.imported} 条，跳过重复 ${result.skipped} 条，更新 ${result.models} 款模型`
      form.closest('article').querySelector('[role=status]').textContent=message
      return toast(message)
    }
    case 'fx':
      await post('/api/fx/override',data)
      await refresh()
      return toast('汇率覆盖已生效')
    case 'settings':
      if(!intervalValues(form))return
      data.blacklist_keywords=words(data.blacklist_keywords)
      const savedSettings=await api('/api/settings','PUT',data)
      if(savedSettings.max_concurrent_accounts!==data.max_concurrent_accounts)throw Error('并发上限未保存')
      pendingLimit=null
      query.metric=data.default_metric
      if(button.value==='all'){
        toast('设置已保存，正在全量重新聚合…')
        await post('/api/settings/reaggregate-all')
      }
      modal.close()
      await refresh()
      return toast('规则与设置已保存')
    case 'loginState':{
      const res=await post('/api/sync/login-state',{
        platform:data.platform,
        account:Number(data.account),
        content:data.content
      })
      form.reset()
      await settings('accounts')
      return toast(`已导入 ${res.cookie_count} 条 Cookie（含 ${res.session_cookie_count} 条会话 Cookie）`)
    }
  }
}
async function run(button,fn) {
  button.disabled=true
  try {await fn()} catch(e){fail(e)} finally {button.disabled=false}
}
document.addEventListener('click',e=>{
  const b=e.target.closest('button[data-a]')
  if(b && b.form?.id==='uploadSettings'){
    if(b.disabled)return
    const form=b.form
    const controls=form.querySelector('fieldset')
    const pending=uploadAction(b.dataset.a,form)
    controls.disabled=true
    pending.finally(()=>controls.disabled=false)
    return
  }
  if(b)run(b,()=>action(b.dataset.a,b.dataset.v,b))
})
document.addEventListener('submit',e=>{
  e.preventDefault()
  const button=e.submitter||e.target.querySelector('button:not([type=button])')
  run(button,()=>save(e.target,button))
})
document.addEventListener('change',async e=>{
  if(e.target.id!=='loginStateFile')return
  const file=e.target.files?.[0]
  if(!file)return
  const form=e.target.closest('form')
  if(form)form.elements.content.value=await file.text()
})
async function start() {
  covers=await api('/static/covers/index.json').catch(()=>({}))
  if(cloudMode){
    const info=await api('/api/overview')
    query.metric=info.default_metric
    await refresh()
    let polling=false
    setInterval(async ()=>{
      if(document.hidden||modal.open||drawer.open||polling)return
      polling=true
      try { await refresh() } catch(e) { fail(e) } finally { polling=false }
    },15000)
    window.addEventListener('focus',()=>{if(!modal.open)reloadData().catch(fail)})
    return
  }
  refreshFleet()
  setInterval(()=>{if(!document.hidden)refreshFleet()},3000)
  const settings=await api('/api/settings')
  query.metric=settings.default_metric
  await Promise.all([refresh(),poll()])
  if(settings.auto_sync_on_open) {
    post('/api/sync/auto-on-open').then(res=>{
      if(res.fleet)return refreshFleet()
      if(res.triggered&&res.job){
        lastJobs.unshift(res.job)
        toast(`已自动启动今日闲鱼补抓（${res.count} 款未更新关注模型）`)
        poll().catch(fail)
      }
    }).catch(()=>{})
  }
  window.addEventListener('focus',()=>{
    if(!modal.open)reloadData().catch(fail)
  })
}
start().catch(fail)

