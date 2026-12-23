"""Search via the PDD homepage. Only observe responses to the submitted search."""
import asyncio
import json
import re
from datetime import datetime
from email.utils import parsedate_to_datetime
from time import time
from urllib.parse import urlsplit, parse_qs
from playwright.async_api import Error, TimeoutError as BrowserTimeout

from ..db import ROOT

HOME = "https://mobile.yangkeduo.com/"
DIAGNOSTICS = ROOT / "data" / "diagnostics" / "pdd"
BUSY = re.compile(r"(?:当前|系统|业务|服务)(?:太|较|异常|正)?繁忙|请求过于频繁|操作太频繁|访问过于频繁")
NETWORK = re.compile(r"网络(?:连接)?(?:异常|错误|繁忙)|无法连接网络|加载失败")
INPUT = 'input[type=search]:visible,input[placeholder]:not([type=password]):not([type=tel]):visible,input[type=text]:visible'
ENTRY = 'a[href*="search"]:visible,[role=search]:visible,[class*="search" i]:visible,[data-testid*="search" i]:visible'

FIBER_CARDS = r"""() => {
    const rows = [], seen = new Set();
    const visible = el => el && el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden';
    const clean = s => (s || '').normalize('NFKC').replace(/[\ue000-\uf8ff]/g, '').replace(/\s+/g, ' ').trim();
    const cutoff = [...document.querySelectorAll('div,span,h2,h3,p')].find(el =>
        !el.childElementCount && /^(猜你喜欢|为你推荐|相似宝贝|相关推荐)$/.test(clean(el.textContent)) && visible(el));
    const findGoods = (card) => {
        let cur = card;
        for (let up = 0; cur && up < 6 && cur !== document.body; up++, cur = cur.parentElement) {
            const keys = Object.keys(cur).filter(k =>
                k.startsWith('__reactFiber') || k.startsWith('__reactInternalInstance') || k.startsWith('__reactProps'));
            for (const fk of keys) {
                let f = cur[fk];
                for (let step = 0; f && step < 15; step++, f = f.return) {
                    const candidates = [f.memoizedProps, f.pendingProps, f.props, f];
                    for (const props of candidates) {
                        if (!props || typeof props !== 'object') continue;
                        const gd = props.goodsData;
                        if (gd && typeof gd === 'object' && (gd.goodsName || gd.goods_name)) {
                            return gd;
                        }
                    }
                }
            }
        }
        return null;
    };
    const parsePrice = (gd) => {
        for (const v of [gd.price, gd.minGroupPrice, gd.min_group_price]) {
            if (Number.isInteger(v) && v > 0) return v / 100;
            if (typeof v === 'string' && /^\d+$/.test(v) && Number(v) > 0) return Number(v) / 100;
        }
        const info = String(gd.priceInfo || '').replace(/[¥,\s]/g, '');
        const m = info.match(/^(\d+(?:\.\d{1,2})?)/);
        if (m) {
            const num = Number(m[1]);
            if (num > 0) return num;
        }
        return null;
    };
    const visited = new Set();
    for (const img of document.images) {
        if (!visible(img) || img.width < 65 || img.height < 65) continue;
        let card = img.parentElement;
        for (let n = 0; card && n < 7 && card !== document.body; n++, card = card.parentElement) {
            if ([...card.querySelectorAll('img')].filter(i => i.width >= 65 && i.height >= 65).length > 1) break;
            if (!visible(card) || (cutoff && cutoff.compareDocumentPosition(card) & Node.DOCUMENT_POSITION_FOLLOWING)) break;
            if (visited.has(card)) break;
            const txt = (card.innerText || '').normalize('NFKC');
            if (!txt.includes('¥')) continue;
            visited.add(card);
            const gd = findGoods(card);
            if (!gd) continue;
            const title = clean(gd.goodsName || gd.goods_name || '');
            const money = parsePrice(gd);
            if (!title || title.length < 3 || !(money > 0)) continue;
            const gid = String(gd.goodsID || gd.goods_id || (title + '@' + money));
            if (seen.has(gid)) break;
            seen.add(gid);
            rows.push({title, price_cny: money, item_url: ''});
            break;
        }
    }
    return rows;
}"""

class SearchError(RuntimeError):
    pass


def parse_goods(payload):
    """Known PDD list fields use integer fen. Do not guess units for other fields."""
    if not isinstance(payload,dict):
        return []
    block = payload.get("data") or payload.get("result") or payload
    if isinstance(block,dict):
        block = block.get("items") or block.get("goods_list") or block.get("goodsList") or block.get("list")
    if not isinstance(block,list):
        return []
    rows = {}
    for item in block:
        if not isinstance(item,dict):
            continue
        goods = item.get("goods") or item
        if not isinstance(goods,dict):
            continue
        gid = str(goods.get("goods_id") or goods.get("goodsId") or "")
        title = goods.get("goods_name") or goods.get("goodsName")
        fen = goods.get("min_group_price") or goods.get("minGroupPrice") or goods.get("group_price")
        if gid.isdecimal() and isinstance(title,str) and title.strip() and str(fen).isdigit() and int(fen)>0:
            rows[gid] = dict(title=title.strip(),price_cny=int(fen)/100,item_url="")
    return list(rows.values())


async def diagnostic(page,info,reason):
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    try:
        DIAGNOSTICS.mkdir(mode=0o700,parents=True,exist_ok=True)
        name = f"{stamp}-a{info['account']}"
        metadata = dict(info,reason=reason,page=urlsplit(page.url).path[:100])
        try:
            image = await page.screenshot(timeout=3500,mask=[page.locator(
                'input,textarea,iframe,canvas,[class*="avatar" i],[class*="phone" i],[class*="qrcode" i]')])
            (DIAGNOSTICS/(name+".png")).write_bytes(image)
            metadata["screenshot"]=name+".png"
        except (Error,OSError):
            metadata["screenshot"]=None
        (DIAGNOSTICS/(name+".json")).write_text(json.dumps(metadata,ensure_ascii=False,indent=2))
        for old in sorted(DIAGNOSTICS.glob("20*-a*.json"))[:-50]:
            old.with_suffix(".png").unlink(missing_ok=True)
            old.unlink(missing_ok=True)
        return f"{info['stage']} · {reason} · "+(metadata["screenshot"] or name+".json")
    except OSError:
        return reason+" · 诊断保存失败"


async def collect(page,url,waiting,resume,cancel,closed):
    from .edge_playwright import CARDS, PlatformBusy, wait_for_human, EMPTY_RESULT, _platform
    keyword = parse_qs(urlsplit(url).query)["search_key"][0]
    info = dict(account=getattr(page,"_tracker_account",1),keyword=keyword,stage="首页",http=[])
    responses=[]
    tasks=set()
    submitted=False
    blocked=None

    async def read(response):
        try:
            payload=await response.json()
            if isinstance(payload,dict):
                message=str(payload.get("error_msg") or payload.get("errorMsg") or "")
                if BUSY.search(message):
                    responses.append("busy")
                rows=parse_goods(payload)
                if rows:
                    responses.append(rows)
        except (ValueError,Error,TypeError):
            return

    def observe(response):
        nonlocal blocked
        resource=response.request.resource_type
        path=urlsplit(response.url).path.lower()
        if _platform(response.url)!="pdd":
            return
        api=submitted and resource in ("fetch","xhr") and "search" in path and not re.search("suggest|hot|history|recommend|hint|complete",path)
        if not api and not (resource=="document" and response.request.frame==page.main_frame):
            return
        info["http"].append([resource,response.status])
        if response.status in (429,503,403):
            blocked=response
        if api and response.ok:
            task=asyncio.create_task(read(response))
            tasks.add(task)
            task.add_done_callback(tasks.discard)

    async def check():
        if cancel.is_set() or closed.is_set():
            raise asyncio.CancelledError
        if blocked:
            retry=blocked.headers.get("retry-after","")
            if retry and not retry.isdigit():
                try:
                    retry=str(max(0,int(parsedate_to_datetime(retry).timestamp()-time())+1))
                except (ValueError,TypeError,OverflowError):
                    retry=""
            reason=await diagnostic(page,info,f"HTTP {blocked.status}")
            raise PlatformBusy(int(retry) if retry.isdigit() else 600,
                               platform_wide=blocked.status!=429,reason=reason)
        body=await page.locator("body").inner_text(timeout=3000)
        path=urlsplit(page.url).path
        if _platform(page.url)!="pdd":
            raise SearchError("跳转到非拼多多页面")
        login=re.search(r"login|passport",path,re.I) or re.search("请先登录|手机号登录|登录后查看",body)
        verify=re.search("captcha|verify|psnl_identify",path,re.I) or re.search("安全验证|滑块验证|验证您的身份|请完成验证|人脸认证|账号可能存在风险",body)
        if login or verify:
            reason=await diagnostic(page,info,"需要登录" if login else "需要验证")
            resume.clear()
            waiting(reason)
            await wait_for_human(resume,cancel,closed)
            if closed.is_set():
                raise asyncio.CancelledError
            return await check()
        if "busy" in responses or (len(body)<550 and BUSY.search(body) and not any(isinstance(r,list) for r in responses)):
            reason=await diagnostic(page,info,"搜索响应繁忙" if "busy" in responses else BUSY.search(body)[0])
            raise PlatformBusy(reason=reason)
        if len(body)<300 and NETWORK.search(body):
            raise SearchError("网络或页面加载异常")
        return body

    page.on("response",observe)
    try:
        await page.goto(HOME,wait_until="domcontentloaded",timeout=20000)
        await asyncio.sleep(3)
        box=page.locator(INPUT).first
        for _ in range(24):
            await asyncio.sleep(.35)
            await check()
            entry=page.locator(ENTRY).first
            if not await box.count() and not await entry.count() and await page.locator("input[type=search]").count():
                # The home page renders the search hint over a hidden input.
                bar=await page.evaluate("""() => {
                  for(let el=document.querySelector('input[type=search]');el && el!==document.body;el=el.parentElement){
                    const r=el.getBoundingClientRect()
                    if(r.top>=0 && r.top<100 && r.width>=180 && r.height>=28 && r.height<=110)
                      return [r.x+r.width/2,r.y+r.height/2]
                  }
                  const r=document.elementFromPoint(innerWidth/2,50)?.getBoundingClientRect()
                  return r && r.top>=0 && r.bottom<=110 && r.width>=60 ? [innerWidth/2,50] : null
                }""")
                if bar:
                    await page.mouse.click(*bar)
                    break
            if await box.count() or await entry.count():
                await (box if await box.count() else entry).click(timeout=3000)
                break
        else:
            raise SearchError("未找到首页搜索入口")
        info["stage"]="搜索框"
        for _ in range(20):
            await asyncio.sleep(.3)
            await check()
            if await box.count() and await box.is_editable(timeout=1500):
                break
        else:
            raise SearchError("未找到可输入的搜索框")
        await asyncio.sleep(2)
        await check()
        await box.fill(keyword,timeout=3000)
        await asyncio.sleep(2)
        await check()
        search=page.get_by_text("搜索",exact=True).filter(visible=True).last
        info["stage"]="搜索结果"
        submitted=True
        if await search.count():
            await search.click(timeout=3000)
        else:
            await box.press("Enter",timeout=3000)
        for i in range(24):
            await asyncio.sleep(.5)
            body=await check()
            if responses:
                return next(r for r in responses if isinstance(r,list))
            if EMPTY_RESULT.search(body) or re.search("没有搜索到相关商品|未找到相关商品",body):
                return []
            if i>=2 and ("search_result" in urlsplit(page.url).path or re.search(r"综合.{0,30}销量",body,re.S)):
                rows=await page.evaluate(FIBER_CARDS)
                if rows:
                    return rows
                rows=await page.evaluate(CARDS)
                if rows:
                    return [{**r,"item_url":""} for r in rows]
        raise SearchError("未识别商品列表或空结果提示")
    except (SearchError,Error) as exc:
        reason=str(exc) if isinstance(exc,SearchError) else ("页面操作超时" if isinstance(exc,BrowserTimeout) else "浏览器操作异常")
        raise SearchError(await diagnostic(page,info,reason)) from exc
    finally:
        page.remove_listener("response",observe)
        for task in list(tasks):
            task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
