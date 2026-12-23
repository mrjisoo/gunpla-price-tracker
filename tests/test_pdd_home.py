import asyncio
import tempfile
from pathlib import Path
from unittest.mock import patch
from playwright.async_api import async_playwright
from app.collectors import edge_playwright as edge, pdd_monitor as pdd
from app.services.catalog_service import build_pdd_url

async def check():
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(channel='chrome')
        page=await browser.new_page()
        async def route(r):
            if r.request.url.endswith('/api/search'):
                if blocked_status:
                    return await r.fulfill(status=blocked_status, headers={'Retry-After':'900'},json={'error_msg':'请求过于频繁'})
                return await r.fulfill(json={'items':[dict(goods_id=123,goods_name='万代 MG 龟霸',min_group_price=18990)]})
            html = """<a href="/search.html">搜索</a>"""
            if r.request.url.endswith("search.html"):
                html = """<input type="search"><button onclick="if(document.querySelector('input').value==='MG 龟霸') fetch('/api/search')">搜索</button>"""
            if busy:
                html="<div>系统繁忙，请稍后再试</div>"
            await r.fulfill(content_type='text/html; charset=utf-8',body=html)
        await page.route("**/*",route)
        async def run():
            return await edge.collect(page,build_pdd_url("MG 龟霸",42),print,asyncio.Event(),asyncio.Event())
        busy=False
        blocked_status=0
        assert (await run())[0]['price_cny']==189.9
        blocked_status=429
        with tempfile.TemporaryDirectory() as d, patch.object(pdd,"DIAGNOSTICS",Path(d)):
            try:
                await run()
            except edge.PlatformBusy as exc:
                assert not exc.platform_wide and exc.seconds==900 and 'HTTP 429' in exc.reason
            else:
                raise AssertionError("expected account-scoped HTTP 429")
        blocked_status=0
        busy=True
        with tempfile.TemporaryDirectory() as d, patch.object(pdd,"DIAGNOSTICS",Path(d)):
            try:
                await run()
            except edge.PlatformBusy as exc:
                assert not exc.platform_wide and '系统繁忙' in exc.reason and list(Path(d).glob('*.png')) and list(Path(d).glob('*.json'))
            else:
                raise AssertionError()
        await browser.close()
        print("home, search, response, busy diagnosis OK")

if __name__=='__main__':
    asyncio.run(check())
