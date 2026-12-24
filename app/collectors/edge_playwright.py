import asyncio
import random
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from urllib.parse import unquote, urlsplit

from playwright.async_api import Error, Page, TimeoutError as PlaywrightTimeoutError, async_playwright

from ..db import ROOT
from . import goofish_monitor as goofish, pdd_monitor

BUSY = re.compile(r"(?:当前|系统|业务|服务|网络)(?:太|较|异常|正)?繁忙|请求过于频繁|操作太频繁|访问过于频繁|请稍后再试")

class PlatformBusy(Exception):
    def __init__(self, seconds=600, platform_wide=False, reason="业务繁忙"):
        self.reason = reason
        self.platform_wide = platform_wide
        self.seconds = max(seconds,600)
        super().__init__("平台繁忙，已暂停派发")

URL_CHALLENGE = re.compile(r"login|passport|verify|captcha", re.I)
BODY_CHALLENGE = re.compile(
    r"滑块|安全验证|请先?登录|扫码登录|请扫码|人机验证|拖动.{0,6}验证|验证您的身份", re.I
)
EMPTY_RESULT = re.compile(
    r"没有找到你想要的宝贝|未找到相关宝贝|暂无相关宝贝|没有找到相关商品|换个关键词试试"
)
SEARCH_UI = re.compile(r"综合[\s\S]{0,60}(?:新降价|新发布|价格|销量)")
CHALLENGE_SELECTOR = (
    'iframe[src*="captcha" i],iframe[src*="verify" i],iframe[src*="login" i],'
    'iframe[src*="passport" i],[class*="baxia-dialog" i],[id*="nc_wrapper" i],'
    '[class*="login-modal" i],[class*="captcha-modal" i]'
)
PROMPT = "检测到登录或验证页面，请在 Chrome 窗口中手动完成后，点击网页上的「我已处理，继续」"

CARDS = r"""() => {
    const xy = location.hostname.endsWith('goofish.com');
    const rows = [], seen = new Set();
    const visible = el => el && el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden';
    const clean = s => (s || '').normalize('NFKC').replace(/[\ue000-\uf8ff]/g, '').replace(/\s+/g,' ').trim();
    const cutoff = [...document.querySelectorAll('div,span,h2,h3,p')].find(el =>
        !el.childElementCount && /^(猜你喜欢|为你推荐|相似宝贝|相关推荐)$/.test(clean(el.textContent)) && visible(el));
    function read(card, url, key, goods = null) {
        if (!visible(card) || seen.has(key) || (cutoff && cutoff.compareDocumentPosition(card) & Node.DOCUMENT_POSITION_FOLLOWING)) return;
        const price = card.querySelector('[class*="price-wrap"],[class*="current-price"],[data-price]') ||
            card.querySelector('[class*="price" i]:not([class*="desc" i]):not(del):not(s)');
        const text = card.innerText.normalize('NFKC');
        const value = price?.innerText.normalize('NFKC') || text;
        const amount = value.match(/¥\s*(\d+(?:\s*\.\s*\d{1,2})?)(?![\d.])/) ||
            (price && value.trim().match(/^(\d+(?:\s*\.\s*\d{1,2})?)元?$/));
        if (!amount || price?.closest('del,s')) return;
        const money = Number(amount[1].replace(/\s/g,''));
        const name = card.querySelector('[class*="main-title"],[class*="wrap-title"],[class*="title" i],[class*="goods-name"]');
        const fullName = goods?.goodsName || goods?.goods_name || goods?.goodsTitle;
        const title = clean((typeof fullName === 'string' && fullName.trim()) ||
            (!xy && (name?.title || name?.getAttribute('aria-label') || card.querySelector('img[alt]')?.alt)) ||
            name?.innerText || card.querySelector('img[alt]')?.alt ||
            text.split('¥')[0].split('\n').find(t=>t.length>=4 && /[a-z\u3400-\u9fff]/i.test(t)));
        if (!(money>0) || title.length<3 || !/[a-z\u3400-\u9fff]/i.test(title) || /^(消息|到第|下一页|上一页|猜你喜欢|登录|搜索|综合排序)/.test(title)) return;
        const condition_tag = clean(card.querySelector('[class*="wrap-cpv"],[class*="condition"]')?.innerText);
        seen.add(key);
        rows.push({title, price_cny:money, item_url:url, condition_tag});
    }
    if (xy) {
        for (const card of document.querySelectorAll('a[href*="/item?"]')) {
            const url = new URL(card.href), id = url.searchParams.get('id');
            if (/^(www\.)?goofish\.com$/.test(url.hostname) && url.pathname==='/item' && /^\d+$/.test(id))
                read(card, 'https://www.goofish.com/item?id='+id, id);
        }
    } else {
        // PDD may return an opaque response. Read only the product bound to
        // the rendered card, never the page's global state or recommendation list.
        function cardGoods(img) {
            let el = img;
            for (let i = 0; el && i < 7; i++, el = el.parentElement) {
                const key = Object.keys(el).find(k => k.startsWith('__reactFiber$'));
                if (!key) continue;
                for (let node = el[key], depth = 0; node && depth < 12; node = node.return, depth++) {
                    const goods = node.memoizedProps?.goods || node.memoizedProps?.goodsData;
                    if (goods && typeof goods === 'object') return goods;
                }
                break;
            }
            return null;
        }
        for (const img of document.images) {
            if (!visible(img) || img.width<65 || img.height<65) continue;
            const goods = cardGoods(img);
            const id = String(goods?.goodsID || goods?.goodsId || goods?.goods_id || '');
            let card = img.parentElement;
            for (let n=0; card && n<7 && card!==document.body; n++,card=card.parentElement) {
                if ([...card.querySelectorAll('img')].filter(i=>i.width>=65 && i.height>=65).length>1) break;
                const link = card.closest('a[href*="goods_id="]') || card.querySelector('a[href*="goods_id="]');
                const before = rows.length;
                read(card, '', id || link?.href || img, goods);
                if (rows.length>before) break;
            }
        }
    }
    return rows;
}"""


async def wait_for_human(resume_event: asyncio.Event, cancel_event: asyncio.Event,
                         *extra: asyncio.Event) -> None:
    tasks = [asyncio.create_task(e.wait()) for e in (resume_event, cancel_event, *extra)]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if cancel_event.is_set():
            raise asyncio.CancelledError
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def open_login_session(
    done_event: asyncio.Event,
    cancel_event: asyncio.Event,
    platform: str = "xianyu",
    account: int = 1,
) -> None:
    if goofish.is_headless() and not goofish.verification_window_enabled():
        raise RuntimeError("无头模式下无法打开扫码登录窗口，请在设置页使用「导入登录态 JSON」")
    session = browser(platform, account, headless=False) if goofish.is_headless() else browser(platform, account)
    async with session as page:
        context = page.context
        closed = asyncio.Event()
        context.on("close", lambda *_: closed.set())

        async def navigate(tab: Page, url: str) -> None:
            try:
                await tab.goto(url, wait_until="domcontentloaded", timeout=15000)
            except PlaywrightTimeoutError:
                pass

        try:
            if platform == "pdd":
                await navigate(page, "https://mobile.yangkeduo.com/login.html")
            elif platform == "both":
                second = await context.new_page()
                await asyncio.gather(
                    navigate(page, "https://www.goofish.com"),
                    navigate(second, "https://mobile.yangkeduo.com/login.html"),
                )
            else:
                await navigate(page, "https://www.goofish.com")
            try:
                await page.bring_to_front()
            except Exception:
                pass
        except Error:
            if not closed.is_set():
                raise
        await wait_for_human(done_event, cancel_event, closed)
        if done_event.is_set() and not cancel_event.is_set() and not closed.is_set():
            targets = ("xianyu", "pdd") if platform == "both" else (platform,)
            for target in targets:
                await goofish.capture_and_save_context_state(
                    context, ROOT, target, account, require_auth=False
                )


def _platform(url: str) -> str | None:
    host = urlsplit(url).hostname or ""
    for platform, domains in (("xianyu", ("goofish.com", "2.taobao.com")),
                              ("pdd", ("yangkeduo.com", "pinduoduo.com"))):
        if any(host == d or host.endswith("." + d) for d in domains):
            return platform
    return None


async def _observe_verification_completion(page: Page, platform: str, account: int,
                                           complete: asyncio.Event) -> None:
    """A visible challenge must clear before an automatic handoff is possible."""
    saw_prompt = False
    while True:
        try:
            body = await page.locator("body").inner_text(timeout=1500)
            if platform == "pdd":
                blocked = any(pdd_monitor.authentication_prompt(urlsplit(page.url).path, body))
            else:
                blocked = (goofish.is_login_url(page.url)
                           or (len(body.strip()) < 600 and bool(goofish.BODY_CHALLENGE.search(body)))
                           or await goofish._has_visible_challenge(page))
            saw_prompt = saw_prompt or blocked
            if saw_prompt and not blocked and _platform(page.url) == platform and body.strip():
                if await goofish.capture_and_save_context_state(page.context, ROOT, platform, account):
                    complete.set()
                    return
        except Error:
            # Navigation or a closed window also wakes the window owner.
            pass
        await asyncio.sleep(1)


async def open_verification_window(
    platform: str, account: int, page_url: str, search_url: str,
    ready: Callable[[], None], confirmed: asyncio.Event, cancel: asyncio.Event,
    proxy_server: str | None = None,
) -> bool:
    """Use the same profile exclusively for a user-driven login or verification."""
    url = urlsplit(page_url)
    same_platform = _platform(page_url) == platform
    xianyu_login = platform == "xianyu" and url.hostname in {"login.taobao.com", "passport.taobao.com"}
    destination = page_url if url.scheme == "https" and (same_platform or xianyu_login) else search_url
    async with browser(platform, account, proxy_server=proxy_server, headless=False) as page:
        closed = asyncio.Event()
        page.on("close", lambda *_: closed.set())
        page.context.on("close", lambda *_: closed.set())
        try:
            await page.goto(destination, wait_until="domcontentloaded", timeout=15000)
        except PlaywrightTimeoutError:
            pass
        except Error:
            if closed.is_set():
                return False
            raise
        if closed.is_set():
            return False
        try:
            await page.bring_to_front()
        except Error:
            if closed.is_set():
                return False
        ready()
        complete = asyncio.Event()
        observer = asyncio.create_task(_observe_verification_completion(page, platform, account, complete))
        try:
            await wait_for_human(confirmed, cancel, closed, complete)
            return (complete.is_set() or confirmed.is_set()) and not closed.is_set()
        finally:
            observer.cancel()
            await asyncio.gather(observer, return_exceptions=True)


async def collect(page: Page, url: str, on_waiting_human: Callable[[str], None],
                  resume_event: asyncio.Event, cancel_event: asyncio.Event) -> list[dict]:
    if cancel_event.is_set():
        raise asyncio.CancelledError
    expected = _platform(url)
    if expected == "xianyu" and isinstance(page, Page):
        account = getattr(page, "_tracker_account", 1)
        return await goofish.collect_xianyu(
            page,
            url,
            on_waiting_human,
            resume_event,
            cancel_event,
            root=ROOT,
            account=account,
            fallback_cards_js=CARDS,
        )
    closed = getattr(page, "_tracker_closed", None)
    if not isinstance(closed, asyncio.Event):
        closed = asyncio.Event()
        page._tracker_closed = closed
        if callable(getattr(page, "on", None)):
            page.on("close", lambda *_: closed.set())
        ctx = getattr(page, "context", None)
        if callable(getattr(ctx, "on", None)):
            ctx.on("close", lambda *_: closed.set())
    if expected=="pdd" and isinstance(page, Page):
        return await pdd_monitor.collect(page,url,on_waiting_human,resume_event,cancel_event,closed)
    try:
        response = await page.goto(url, wait_until="domcontentloaded", timeout=20000)
        if expected=="pdd" and getattr(response, "status", None) in (429,503):
            value = response.headers.get("retry-after","")
            if value and not value.isdigit():
                from email.utils import parsedate_to_datetime
                from time import time
                try:
                    value = str(max(0, int(parsedate_to_datetime(value).timestamp()-time())+1))
                except (TypeError, ValueError, OverflowError):
                    value = ""
            raise PlatformBusy(int(value) if value.isdigit() else 600, platform_wide=response.status!=429)
    except PlaywrightTimeoutError:
        pass
    for attempt in range(12):
        await asyncio.sleep(0.5)
        while True:
            if cancel_event.is_set() or closed.is_set():
                raise asyncio.CancelledError
            body = await page.locator("body").inner_text()
            if expected=="pdd" and BUSY.search(body) and not URL_CHALLENGE.search(unquote(page.url)):
                raise PlatformBusy()
            url_blocked = bool(URL_CHALLENGE.search(unquote(page.url)))
            empty_page = bool(EMPTY_RESULT.search(body))
            search_ready = empty_page or bool(SEARCH_UI.search(body))
            body_blocked = (
                not search_ready
                and len(body.strip()) < 600
                and bool(BODY_CHALLENGE.search(body))
            )
            modal_blocked = False
            if not (url_blocked or body_blocked):
                challenge = page.locator(CHALLENGE_SELECTOR).filter(visible=True)
                if await challenge.count() > 0:
                    box = await challenge.first.bounding_box()
                    modal_blocked = not box or (box["width"] >= 100 and box["height"] >= 80)
            if not (url_blocked or modal_blocked or body_blocked):
                break
            resume_event.clear()
            on_waiting_human(PROMPT)
            try:
                if callable(getattr(page, "bring_to_front", None)):
                    await page.bring_to_front()
            except Exception:
                pass
            await wait_for_human(resume_event, cancel_event, closed)
            if closed.is_set():
                raise asyncio.CancelledError
        if not expected or _platform(page.url) != expected:
            raise RuntimeError("请返回原平台搜索页面")
        if EMPTY_RESULT.search(body):
            return []
        rows = await page.evaluate(CARDS)
        if rows:
            return rows
        if attempt == 1:
            await page.evaluate("window.scrollBy(0, 550)")
    return []


@asynccontextmanager
async def browser(
    platform: str = "xianyu", account: int = 1, proxy_server: str | None = None,
    *, headless: bool | None = None,
) -> AsyncIterator[Page]:
    if platform not in ("xianyu", "pdd") or not goofish.is_valid_account(account):
        raise ValueError("平台或账号无效")
    folder = "edge_profile" if (platform, account) == ("xianyu", 1) else f"profiles/{platform}-{account}"
    snapshot = goofish.load_login_state(ROOT, platform, account)
    context_overrides = goofish.build_context_overrides(snapshot) if platform == "xianyu" else {}
    channel = goofish.resolve_browser_channel()
    launch_kwargs: dict = {
        "headless": goofish.is_headless() if headless is None else headless,
        "args": goofish.build_chromium_launch_args(),
        **context_overrides,
    }
    if channel is not None:
        launch_kwargs["channel"] = channel
    if proxy_server:
        launch_kwargs["proxy"] = {"server": proxy_server}
    async with async_playwright() as playwright:
        context = await playwright.chromium.launch_persistent_context(
            str(ROOT / "data" / folder), **launch_kwargs
        )
        try:
            if platform == "xianyu":
                await context.add_init_script(goofish.ANTI_DETECT_INIT_SCRIPT)
            await goofish.restore_context_state(context, ROOT, platform, account)
            page = context.pages[0] if context.pages else await context.new_page()
            page._tracker_platform = platform
            page._tracker_account = account
            yield page
        finally:
            try:
                await goofish.capture_and_save_context_state(
                    context, ROOT, platform, account, require_auth=True
                )
            except Exception:
                pass
            try:
                await context.close()
            except Exception:
                pass


async def delay() -> None:
    await asyncio.sleep(random.uniform(4, 7))
