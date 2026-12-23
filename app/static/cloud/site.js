const $ = s => document.querySelector(s)
const h = v => String(v).replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';')
const money = n => '¥'+n.toFixed(2)
const platforms = {all:'综合',xianyu:'闲鱼',pdd:'拼多多'}
const metrics = {mainstream:'主流价',low_cluster:'低价带均价',min:'最低价'}
let etag=''
let data={models:[],stars:[]}, covers={}, tab='all', register=false, revision=0, timer
async function api(path,method='GET',body={}) {
  const res=await fetch('/api/'+path,method==='GET'?{}:{
    method,headers:{'Content-Type':'application/json'},body:JSON.stringify(body)
  })
  if(!res.ok){
    const detail=(await res.json().catch(()=>({}))).detail
    throw Error(typeof detail==='string'?detail:'请检查输入格式并重试')
  }
  return res.json()
}
function notify(e){
  clearTimeout(timer)
  $('#notice').textContent=e.message
  $('#notice').hidden=false
  timer=setTimeout(()=>$('#notice').hidden=true,4000)
}
function draw(){
  const platform=$('#platform').value, grade=$('#grade').value
  const query=$('#query').value.trim().toLowerCase()
  const quote=m=>m.latest[platform]
  const star=m=>data.stars.includes(m.slug)
  const good=m=>quote(m)?.signal==='BUY_NOW'
  const priced=data.models.filter(quote)
  const updated=priced.map(m=>quote(m).updated_at).sort().at(-1)
  $('#summary').textContent=data.models.length+' 款模型 · '+priced.length+' 款有报价 · '+priced.filter(good).length+' 款好价'
  $('#time').textContent=updated?'最近更新 '+new Date(updated).toLocaleString('zh-CN',{hour12:false}):'等待采集端更新'
  $('#user').textContent=data.name||''
  $('#account').textContent=data.name?'退出':'登录 / 注册'
  document.querySelectorAll('[data-type]').forEach(b=>b.classList.toggle('active',b.dataset.type===tab))
  const models=data.models.filter(m=>(!grade||grade===m.grade)
    && [m.name_zh,m.name_en,m.code,m.series,m.grade].join(' ').toLowerCase().includes(query)
    && (tab==='all'||(tab==='buy'?good(m):star(m))))
  models.sort((a,b)=>Number(good(b))-Number(good(a))||
    (quote(a)?.price??Infinity)-(quote(b)?.price??Infinity)||a.code.localeCompare(b.code))
  $('#empty').textContent=models.length?'':!data.models.length?'等待首批模型同步':tab==='star'?'点击模型右上角的星标，关注它的价格。':'没有符合条件的模型'
  $('#list').innerHTML=models.map(m=>{
    const q=quote(m), cover=covers[m.slug]
    const img=cover&&cover[3]===m.name_en?'<img loading="lazy" alt="" src="/covers/'+encodeURIComponent(cover[0])+'.jpg">':''
    return '<article data-slug="'+h(m.slug)+'"><button class="model"><span class="art">'+(img?img+img:h(m.grade))+
      '</span><span class="info"><span class="name" title="'+h(m.name_zh)+'">'+h(m.name_zh)+'</span>'+
      (q?'<span class="price">'+money(q.price)+(good(m)?'<em>好价</em>':'')+'</span><small>'+metrics[m.metric]+' · '+q.day+'</small>':
       '<small>近 30 天暂无报价</small>')+'</span></button><button class="star" aria-label="'+(star(m)?'取消关注':'关注')+
       '" aria-pressed="'+star(m)+'">'+(star(m)?'★':'☆')+'</button></article>'
  }).join('')
}
async function refresh(){
  const id=++revision
  const result=await fetch('/api/market',{headers:etag?{'If-None-Match':etag}:{}})
  if(result.status===304)return
  if(!result.ok)throw Error('行情刷新失败，请稍后重试')
  const next=await result.json()
  if(id!==revision)return
  if(!next.name&&tab==='star')tab='all'
  etag=result.headers.get('ETag')
  data=next
  draw()
}
function auth(mode=false){
  register=mode
  $('#auth h2').textContent=$('#credentials button').textContent=mode?'注册':'登录'
  $('#switch').textContent=mode?'已有账户，去登录':'创建新账户'
  $('#auth [role=alert]').textContent=''
  $('#credentials [name=password]').autocomplete=mode?'new-password':'current-password'
  if(!$('#auth').open)$('#auth').showModal()
}
$('#account').onclick=async()=>{
  if(!data.name)return auth()
  try{await api('logout','POST');await refresh()}catch(e){notify(e)}
}
$('#switch').onclick=()=>auth(!register)
$('#credentials').onsubmit=async e=>{
  e.preventDefault()
  const form=e.currentTarget
  try{
    await api(register?'register':'login','POST',Object.fromEntries(new FormData(form)))
    $('#auth').close()
    await refresh()
  }catch(err){$('#auth [role=alert]').textContent=err.message}
}
$('#auth').onclose=()=>$('#credentials').reset()
document.querySelectorAll('.close').forEach(b=>b.onclick=()=>b.closest('dialog').close())
$('#tabs').onclick=e=>{
  const type=e.target.dataset.type
  if(!type)return
  if(type==='star'&&!data.name)return auth()
  tab=type
  draw()
}
$('#query').oninput=$('#grade').onchange=$('#platform').onchange=draw
$('#list').onclick=async e=>{
  const card=e.target.closest('article')
  if(!card)return
  const slug=card.dataset.slug
  try{
    if(e.target.closest('.star')){
      if(!data.name)return auth()
      await api('watch','PUT',{slug,enabled:!data.stars.includes(slug)})
      return await refresh()
    }
    const m=data.models.find(m=>m.slug===slug)
    const quotes=await api('history?slug='+encodeURIComponent(slug))
    $('#detail h2').textContent=m.name_zh
    $('#detail section').innerHTML='<small>'+h(m.code)+' · 税前定价 '+m.msrp_jpy+' 日元 · 近 30 天</small>'+
      (quotes.length?'<table><thead><tr><th>日期</th><th>平台</th><th>'+metrics[m.metric]+'</th><th>最低价</th></tr></thead><tbody>'+
      quotes.map(q=>'<tr><td>'+q.day.slice(5)+'</td><td>'+platforms[q.platform]+'</td><td>'+money(q.price)+'</td><td>'+money(q.minimum)+'</td></tr>').join('')+
      '</tbody></table>':'<p>暂无报价</p>')
    $('#detail').showModal()
  }catch(err){notify(err)}
}
fetch('/covers/index.json').then(r=>r.json()).then(c=>{covers=c;draw()}).catch(()=>{})
refresh().catch(notify)
setInterval(()=>{if(!document.hidden)refresh().catch(notify)},15000)
