import asyncio,tempfile
from pathlib import Path
from unittest.mock import patch
from playwright.async_api import BrowserType
from app.collectors import edge_playwright as edge
async def check():
    original=BrowserType.launch_persistent_context
    async def headless(self,*args,**kw):
        kw.update(headless=True)
        return await original(self,*args,**kw)
    ready=asyncio.Barrier(4)
    async def visit(p,n,write):
        async with edge.browser(p,n) as page:
            await page.route('**/*',lambda r:r.fulfill(content_type="text/html",body='<body>本地测试</body>'))
            await page.goto('http://localhost:8127/')
            if write:
                await page.evaluate("v=>localStorage.slot=v",p+str(n))
            await asyncio.wait_for(ready.wait(),20)
            assert await page.evaluate("localStorage.slot")==p+str(n)
    with tempfile.TemporaryDirectory() as tmp,patch.object(edge,'ROOT',Path(tmp)),patch.object(BrowserType,'launch_persistent_context',headless):
        for write in (True,False):
            await asyncio.gather(*(visit(p,n,write) for p in ('xianyu','pdd') for n in (1,2)))
        print('4 concurrent Chrome contexts isolated across relaunch OK')
if __name__=='__main__':asyncio.run(check())
