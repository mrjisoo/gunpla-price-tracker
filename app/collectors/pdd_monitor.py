"""Search via the PDD homepage. Only observe responses to the submitted search."""
import asyncio
import json
import re
from datetime import datetime
from email.utils import parsedate_to_datetime
from time import time
from urllib.parse import urlsplit, parse_qs, urljoin
from playwright.async_api import Error, TimeoutError as BrowserTimeout

from ..db import ROOT

HOME = "https://mobile.yangkeduo.com/"
DIAGNOSTICS = ROOT / "data" / "diagnostics" / "pdd"
BUSY = re.compile(r"(?:当前|系统|业务|服务)(?:太|较|异常|正)?繁忙|请求过于频繁|操作太频繁|访问过于频繁")
NETWORK = re.compile(r"网络(?:连接)?(?:异常|错误|繁忙)|无法连接网络|加载失败")
INPUT = 'input[type=search]:visible,input[placeholder]:not([type=password]):not([type=tel]):visible,input[type=text]:visible'
ENTRY = 'a[href*="search"]:visible,[role=search]:visible,[class*="search" i]:visible,[data-testid*="search" i]:visible'

class SearchError(RuntimeError):
    pass


def authentication_prompt(path: str, body: str) -> tuple[bool, bool]:
    login = re.search(r"login|passport", path, re.I) or re.search("请先登录|手机号登录|登录后查看", body)
    verify = re.search("captcha|verify|psnl_identify", path, re.I) or re.search(
        "安全验证|滑块验证|验证您的身份|请完成验证|人脸认证|账号可能存在风险", body)
    return bool(login), bool(verify)


def _goods_list(payload):
    for _ in range(4):
        if isinstance(payload, list):
            return payload
        if not isinstance(payload, dict):
            break
        for key in ("items", "goods_list", "goodsList", "list"):
            if isinstance(payload.get(key), list):
                return payload[key]
        payload = payload.get("data") or payload.get("result")
    return []


def _goods_id(goods):
    gid = goods.get("goods_id") or goods.get("goodsId") or goods.get("goodsID")
    if not gid:
        link = goods.get("linkURL") or goods.get("goods_url") or goods.get("goodsUrl")
        if not isinstance(link, str):
            return ""
        try:
            url = urlsplit(urljoin(HOME, link))
            if url.scheme != "https" or url.hostname not in ("mobile.yangkeduo.com", "www.yangkeduo.com"):
                return ""
            if url.path not in ("/goods.html", "/goods"):
                return ""
            gid = parse_qs(url.query).get("goods_id", [""])[0]
        except ValueError:
            return ""
    gid = str(gid)
    return gid if gid.isascii() and gid.isdigit() and len(gid) <= 32 else ""


def parse_goods(payload):
    """Known PDD list fields use integer fen. Do not guess units for other fields."""
    rows = {}
    for item in _goods_list(payload):
        if not isinstance(item, dict):
            continue
        goods = item.get("goods") or item
        if not isinstance(goods, dict):
            continue
        gid = _goods_id(goods)
        title = goods.get("goods_name") or goods.get("goodsName") or goods.get("goodsTitle")
        fen = goods.get("min_group_price") or goods.get("minGroupPrice") or goods.get("group_price")
        if not gid or not isinstance(title, str) or not title.strip():
            continue
        if not str(fen).isascii() or not str(fen).isdigit() or int(fen) <= 0:
            continue
        rows[gid] = dict(title=title.strip(), price_cny=int(fen) / 100, item_url="")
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
    from .goofish_monitor import HumanVerificationRequired, verification_window_enabled
    keyword = parse_qs(urlsplit(url).query)["search_key"][0]
    info = dict(account=getattr(page,"_tracker_account",1),keyword=keyword,stage="首页",http=[])
    responses=[]
    tasks=set()
    pending_search=set()
    submitted=False
    blocked=None

    async def read(response):
        try:
            payload=await response.json()
            if isinstance(payload, dict):
                message = str(payload.get("error_msg") or payload.get("errorMsg") or "")
                if BUSY.search(message):
                    responses.append("busy")
                    return
            rows = parse_goods(payload)
            if rows:
                responses.append(rows)
        except (ValueError,Error,TypeError):
            return

    def search_request(request):
        if not submitted or request.resource_type not in ("fetch", "xhr") or _platform(request.url) != "pdd":
            return False
        path = urlsplit(request.url).path.lower()
        return "search" in path and not re.search("suggest|hot|history|recommend|hint|complete", path)

    def observe(response):
        nonlocal blocked
        resource=response.request.resource_type
        if _platform(response.url)!="pdd":
            return
        api=search_request(response.request)
        if not api and not (resource=="document" and response.request.frame==page.main_frame):
            return
        info["http"].append([resource,response.status])
        if response.status in (429,503,403):
            blocked=response
        pending_search.discard(response.request)
        if api and response.ok:
            task=asyncio.create_task(read(response))
            tasks.add(task)
            task.add_done_callback(tasks.discard)

    def track_search(request):
        if search_request(request):
            pending_search.add(request)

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
        login, verify = authentication_prompt(path, body)
        if login or verify:
            reason=await diagnostic(page,info,"需要登录" if login else "需要验证")
            if verification_window_enabled():
                raise HumanVerificationRequired(reason, page.url)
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
    page.on("request", track_search)
    page.on("requestfailed", pending_search.discard)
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
            if i < 23 and (pending_search or tasks):
                continue
            if EMPTY_RESULT.search(body) or re.search("没有搜索到相关商品|未找到相关商品",body):
                return []
            if i>=2 and ("search_result" in urlsplit(page.url).path or re.search(r"综合.{0,30}销量",body,re.S)):
                rows=await page.evaluate(CARDS)
                if rows:
                    return rows
        raise SearchError("未识别商品列表或空结果提示")
    except (SearchError,Error) as exc:
        reason=str(exc) if isinstance(exc,SearchError) else ("页面操作超时" if isinstance(exc,BrowserTimeout) else "浏览器操作异常")
        raise SearchError(await diagnostic(page,info,reason)) from exc
    finally:
        page.remove_listener("response",observe)
        page.remove_listener("request", track_search)
        page.remove_listener("requestfailed", pending_search.discard)
        for task in list(tasks):
            task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
