import asyncio
import random
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from urllib.parse import unquote, urlsplit

from playwright.async_api import Error, Page, TimeoutError as PlaywrightTimeoutError, async_playwright

from ..db import ROOT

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
PROMPT = "检测到登录或验证页面，请在 Edge 窗口中手动完成后，点击网页上的「我已处理，继续」"

CARDS = r"""() => {
    const output = [], used = new Set();
    const visible = el => el && el.getClientRects().length &&
        getComputedStyle(el).visibility === 'visible';
    let recHeading = null;
    for (const el of document.querySelectorAll('h1,h2,h3,h4,div,span,p')) {
        if (!visible(el) || el.children.length > 1) continue;
        const txt = (el.innerText || '').trim();
        if (txt === '猜你喜欢' || txt === '为你推荐' || txt === '相似宝贝') {
            recHeading = el;
            break;
        }
    }
    const candidates = document.querySelectorAll(
        'a[href],article,li,[class*="card" i],[class*="goods" i],[class*="item" i],img'
    );
    for (const seed of candidates) {
        if (!visible(seed)) continue;
        if (recHeading && (recHeading.compareDocumentPosition(seed) & Node.DOCUMENT_POSITION_FOLLOWING)) continue;
        let card = seed;
        for (let depth=0; card && depth<5 && card!==document.body; depth++,card=card.parentElement) {
            if (used.has(card)) break;
            if (recHeading && (recHeading.compareDocumentPosition(card) & Node.DOCUMENT_POSITION_FOLLOWING)) break;
            const text = card.innerText?.trim();
            if (!text || text.length>500 || card.querySelectorAll('a[href]').length>1) continue;
            const priceNode = card.querySelector('[class*="price" i]');
            const priceText = visible(priceNode) ? priceNode.innerText : '';
            const joinDecimal = s => s.replace(/(\d)\s*\.\s*(?=\d)/g,'$1.');
            const normalized = joinDecimal(text);
            const money = normalized.match(/[¥￥]\s*(\d+(?:\.\d+)?)/) ||
                normalized.match(/(\d+(?:\.\d+)?)\s*元/) ||
                joinDecimal(priceText).match(/(\d+(?:\.\d+)?)/) ||
                normalized.match(/(?:^|\n)\s*(\d+(?:\.\d+)?)\s*(?:\n|$)/);
            if (!money) continue;
            const title = normalized.replace(money[0],'\n').split('\n').map(t=>t.trim())
                .filter(t=>/[a-z\u3400-\u9fff]/i.test(t)).sort((a,b)=>b.length-a.length)[0]
                || card.querySelector('img')?.alt;
            if (!title || title.length<2) continue;
            if ([...used].some(other=>card.contains(other)||other.contains(card))) break;
            used.add(card);
            const link = card.closest('a[href]') || card.querySelector('a[href]');
            output.push({title, price_cny:Number(money[1]),
                item_url:link && /^https?:/.test(link.href) ? link.href : ''});
            break;
        }
    }
    return output;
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
) -> None:
    async with browser() as page:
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


def _platform(url: str) -> str | None:
    host = urlsplit(url).hostname or ""
    for platform, domains in (("xianyu", ("goofish.com", "2.taobao.com")),
                              ("pdd", ("yangkeduo.com", "pinduoduo.com"))):
        if any(host == d or host.endswith("." + d) for d in domains):
            return platform
    return None


async def collect(page: Page, url: str, on_waiting_human: Callable[[str], None],
                  resume_event: asyncio.Event, cancel_event: asyncio.Event) -> list[dict]:
    if cancel_event.is_set():
        raise asyncio.CancelledError
    closed = asyncio.Event()
    if callable(getattr(page, "on", None)):
        page.on("close", lambda *_: closed.set())
    ctx = getattr(page, "context", None)
    if callable(getattr(ctx, "on", None)):
        ctx.on("close", lambda *_: closed.set())
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=20000)
    except PlaywrightTimeoutError:
        pass
    expected = _platform(url)
    for attempt in range(12):
        await asyncio.sleep(0.5)
        while True:
            if cancel_event.is_set() or closed.is_set():
                raise asyncio.CancelledError
            body = await page.locator("body").inner_text()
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
async def browser() -> AsyncIterator[Page]:
    async with async_playwright() as playwright:
        context = await playwright.chromium.launch_persistent_context(
            str(ROOT / "data/edge_profile"), channel="msedge", headless=False
        )
        try:
            yield context.pages[0] if context.pages else await context.new_page()
        finally:
            try:
                await context.close()
            except Exception:
                pass


async def delay() -> None:
    await asyncio.sleep(random.uniform(4, 7))
