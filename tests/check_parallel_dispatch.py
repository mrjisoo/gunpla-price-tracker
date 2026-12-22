import asyncio,os,tempfile,sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch
from app.services import sync_service as s
from app.db import init_db, transaction
from app.collectors import edge_playwright as e

@asynccontextmanager
async def browser(p,n):
    yield (p,n)
async def delay():
    await asyncio.sleep(.01)
async def until(fn):
    for _ in range(200):
        if fn():return
        await asyncio.sleep(.01)
    raise AssertionError("timeout")
async def test():
    m=s.SyncManager()
    with transaction() as db:
        for p in ['xianyu','pdd']:
            db.execute("INSERT INTO app_settings VALUES (?, 'true',?)",(f'_acct_{p}_ready',s.now()))
    for p in ['xianyu','pdd']:m.configure(p,True)
    calls=[]; wait=asyncio.Event()
    async def collect(page,url,cb,resume,cancel):
        calls.append((page,url))
        await wait.wait()
        await asyncio.sleep(.02)
        return [dict(title='test',price_cny=88)]
    async def dispatch(a,n):
        await a.gate.wait()
    def select(*args):
        return [dict(id=i,name_zh=str(i),xianyu_url='x'+str(i),pdd_url='p'+str(i)) for i in range(14)]
    with patch.object(e,'browser',browser), patch.object(e,'collect',collect), patch.object(e,'delay',delay), patch.object(s,'_select',select), patch.object(s.pricing_engine,'ingest_listings') as ingest,patch.object(m,'dispatch',dispatch):
        job=m.trigger_sync('auto',scope='all')
        x,p=job['job_ids']
        await until(lambda:len(calls)==4)
        assert len(set(k for k,v in calls))==4
        m.pause_job(x);wait.set()
        await until(lambda:s.get_job(p)['processed_items']>=6)
        assert s.get_job(x)['status']=='paused' and s.get_job(x)['processed_items']==2
        m.cancel_job(p)
        m.resume_job(x)
        await until(lambda:not m.active)
        assert s.get_job(p)['status']=='cancelled'
        assert s.get_job(x)['status']=='completed' and s.get_job(x)['scope']['quotes']==14
        assert len(set(v for k,v in calls if k[0]=='xianyu'))==14
        assert len([v for k,v in calls if k[0]=='xianyu'])==14
        print('4 independent workers, pause, cancel, resume, no duplicates OK')
        async def verify(page,url,cb,resume,cancel):
            if url=='x0':
                cb('verify');await resume.wait()
            return []
        with patch.object(e,'collect',verify):
            key=m.trigger_sync('auto',scope='all',platforms=['xianyu'])['id']
            await until(lambda:s.get_job(key)['processed_items']==13)
            m.resume_job(key,1);await until(lambda:not m.active)
            assert s.get_job(key)['status']=='completed'
            print('verification isolated OK')
        async def limited(page,url,*args):
            if page==('pdd',1) and url=='p0' and not retried:
                retried.append(url)
                raise e.PlatformBusy()
            served.append((url,page))
            return []
        retried=[];served=[]
        async def limited_ok(page,url,*args):
            await limited(page,url,*args)
            return [dict(title='item',price_cny=100)]
        with patch.object(e,'collect',limited_ok):
            key=m.trigger_sync('auto',scope='all',platforms=['pdd'])['id']
            await until(lambda:s.get_job(key)['processed_items']==13)
            assert m.cooldown(1)>s.time.time() and not m.cooldown(2)
            assert all(n==('pdd',2) and u!='p0' for u,n in served)
            try:m.resume_job(key,1)
            except ValueError:pass
            else:raise AssertionError()
            m.active[key].workers[1]['until']=0
            m.resume_job(key,1)
            await until(lambda:not m.active)
            assert served[-1]==('p0',('pdd',1)) and s.get_job(key)['status']=='completed'
            print('account cooldown isolated, original model retained OK')
        with transaction() as db:db.execute("DELETE FROM app_settings WHERE key='_pdd_until_1'")
        async def busy(*args): raise e.PlatformBusy(platform_wide=True)
        with patch.object(e,'collect',busy):
            key=m.trigger_sync('auto',scope='all',platforms=['pdd'])['id']
            await until(lambda:s.get_job(key)['status']=='paused')
            assert s.get_job(key)['processed_items']==0 and m.cooldown()>s.time.time()
            try:m.resume_job(key)
            except ValueError:pass
            else:raise AssertionError()
            m.cancel_job(key);await until(lambda:not m.active)
            print('busy detection, retry gate, cancel while paused OK')
    a=s.Active('auto',True,platform='pdd')
    await asyncio.wait_for(asyncio.gather(m.dispatch(a,1),m.dispatch(a,2)),.2)
    try:await asyncio.wait_for(m.dispatch(a,1),.04)
    except TimeoutError:pass
    else:raise AssertionError()
    print('two independent PDD clocks OK')
    class Body:
        async def inner_text(self): return '当前业务繁忙，请稍后再试'
    class Page:
        url='https://mobile.yangkeduo.com/search_result.html'
        async def goto(self,*args,**kwargs):pass
        def locator(self,*args):return Body()
    try:await e.collect(Page(),Page.url,print,asyncio.Event(),asyncio.Event())
    except e.PlatformBusy:print('PDD busy page OK')
    else:raise AssertionError()
if __name__=='__main__':
    with tempfile.TemporaryDirectory() as d:
        os.environ['GUNPLA_DB_PATH']=str(Path(d)/'test.db')
        init_db()
        asyncio.run(test())
