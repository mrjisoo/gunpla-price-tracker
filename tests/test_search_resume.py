import asyncio, tempfile, os
from contextlib import asynccontextmanager
from unittest.mock import patch
from app.services import sync_service as s
from app.db import init_db
from app.services import catalog_service as c

@asynccontextmanager
async def browser(*args,**kwargs):
    yield None

async def main():
    init_db()
    c.seed_catalog_if_needed()
    kits=c.list_kits()
    print('levels',sum(len(c.search_terms(k,'xianyu'))>1 for k in kits))
    calls=[]
    hold=asyncio.Event()
    async def collect(page,url,*args):
        calls.append(url)
        if len(calls)==1:return []
        if len(calls)==3:await hold.wait()
        return [dict(title='万代 MG 巴巴托斯高达 全新未拆',price_cny=220)]
    async def delay(): pass
    with patch.object(s.edge,'browser',browser),patch.object(s.edge,'delay',delay),patch.object(s.edge,'collect',collect):
        m=s.SyncManager()
        key=m.trigger_sync('edge_playwright','kit_ids',kit_ids=[147,131],platforms=['xianyu'])['id']
        for _ in range(100):
            if len(calls)>=3:break
            await asyncio.sleep(.02)
        print(s.get_job(key)['message'],len(calls))
        assert s.get_job(key)['processed_items']==1 and calls[0]!=calls[1]
        print(c.get_kit_samples(147)['valid'][0]['confidence'])
        await m.stop()
        m=s.SyncManager()
        j=m.resume_job(key)
        assert j['scope']['plan']==[131]
        await m.active[j['id']].task
        print(s.get_job(j['id'])['status'],s.get_job(j['id'])['message'])
        assert s.get_job(j['id'])['status']=='completed'

if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp:
        os.environ['GUNPLA_DB_PATH']=tmp+'/test.db'
        asyncio.run(main())
