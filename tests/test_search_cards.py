import asyncio
import os
import tempfile
from pathlib import Path

from playwright.async_api import async_playwright
from app.collectors.edge_playwright import CARDS
from app.services import catalog_service as catalog, pricing_engine as engine
from app.db import init_db, transaction, find_kit


async def check():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel='chrome')
        page = await browser.new_page()
        await page.route('**/*', lambda r: r.fulfill(content_type='text/html; charset=utf-8',body='<div>消息<br>25</div><div>到第<br>2</div>'))
        await page.goto('https://www.goofish.com/search')
        assert await page.evaluate(CARDS) == []
        card = """<a href="/item?id=1"><div class="main-title--x">万代 MG 00-Q 量子高达</div>
            <div class="row2-wrap-cpv--x">全新未拆</div>
            <div class="price-wrap--x">￥<br>180<br>.90</div><del>￥300</del>69人想要</a>"""
        await page.set_content(card*2+'<div>猜你喜欢</div>'+card.replace('id=1','id=2'))
        rows = await page.evaluate(CARDS)
        assert len(rows)==1 and rows[0]['price_cny']==180.9 and rows[0]['condition_tag']=='全新未拆',rows
        await page.goto('https://mobile.yangkeduo.com/search_result.html')
        await page.set_content('<div><img width="140" height="140"><div>万代 MG 00Q 量子高达</div><div>¥<span>172</span>.80</div>已拼120件</div>')
        pdd = await page.evaluate(CARDS)
        assert len(pdd)==1 and pdd[0]['price_cny']==172.8,pdd
        await browser.close()
    init_db()
    catalog.seed_catalog_if_needed()
    with transaction(write=False) as db:
        kit=find_kit(db,86)
        assert not engine.title_error(kit,'ＭＧ 00-Q','ＭＧ 00-Q')
        assert engine.title_error(kit,'HG 00Q','HG 00Q')
        assert engine.title_error(kit,'MG 00Q 全刃','MG 00Q 全刃')
        assert catalog.search_term(kit,'xianyu')=='MG 00Q'
        kit['search_keyword_xianyu']='自定义'
        assert catalog.search_term(kit,'xianyu')=='自定义'
    for expected in [1,0]:
        result=engine.ingest_listings(86,'xianyu',rows+[dict(title='RG 海牛全新',price_cny=180)],'edge_playwright')
        assert result['batch_stats']==dict(raw=2,valid=expected,filtered=2-expected),result['batch_stats']
    print('OK')

if __name__=='__main__':
    with tempfile.TemporaryDirectory() as d:
        os.environ['GUNPLA_DB_PATH']=str(Path(d)/'check.db')
        asyncio.run(check())
