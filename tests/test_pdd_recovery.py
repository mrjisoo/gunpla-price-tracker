import asyncio
from contextlib import asynccontextmanager
from unittest.mock import MagicMock

import pytest

from app.collectors import edge_playwright as edge
from app.fleet_client import identity
from app.services import settings_service, sync_service


@pytest.mark.parametrize("failure", ["search", "closed", "launch"])
def test_pdd_restarts_same_account_and_resumes_unfinished_model(kit, db, monkeypatch, failure):
    identity()
    mgr = sync_service.SyncManager()
    mgr._save_pool_state("pdd", [1], [1])
    settings_service.update_settings({"max_concurrent_accounts": 1})
    launches, delays, searches = [], [], []

    @asynccontextmanager
    async def browser(platform, account, **kwargs):
        launches.append(account)
        if failure=="launch" and len(launches)==1:
            raise RuntimeError("temporary browser startup failure")
        page=MagicMock()
        yield page

    async def collect(page,url,verify,resume,cancel):
        searches.append(url)
        if len(searches)==1 and failure=="search":
            raise edge.pdd_monitor.SearchError("未识别商品列表或空结果提示")
        if len(searches)==1 and failure=="closed":
            raise asyncio.CancelledError
        return [{"title":"万代 MG 测试 全新未拼","price_cny":180}]

    async def wait(delay):
        delays.append(delay)
        await asyncio.sleep(0)

    monkeypatch.setattr(edge,"browser",browser)
    monkeypatch.setattr(edge,"collect",collect)
    monkeypatch.setattr(mgr,"wait_for_browser_recovery",wait)
    monkeypatch.setattr(mgr,"schedule_next_search",lambda *_:None)

    async def scenario():
        job=mgr.trigger_sync("edge_playwright",scope="kit_ids",kit_ids=[kit],platforms=["pdd"],fleet=True)
        await asyncio.wait_for(mgr.active[job["id"]].task, 5)
        saved=sync_service.get_job(job["id"])
        assert saved["status"]=="completed", saved["message"]
        assert saved["processed_items"]==1 and saved["scope"]["workers"][0]["errors"]==1
        assert launches==[1,1]
        assert delays==[30]
        assert db.execute("SELECT count(*) FROM fleet_outbox").fetchone()[0]==1
        assert db.execute("SELECT count(*) FROM sync_checks").fetchone()[0]==1
    asyncio.run(scenario())


def test_pdd_repeated_errors_pause_for_manual_recovery(kit, db, monkeypatch):
    identity()
    mgr=sync_service.SyncManager()
    mgr._save_pool_state("pdd",[1],[1])
    settings_service.update_settings({"max_concurrent_accounts":1})
    attempts=[]
    delays=[]
    @asynccontextmanager
    async def browser(platform,account,**kwargs):
        yield MagicMock()

    async def collect(*args):
        attempts.append(1)
        if len(attempts)<=4:
            raise edge.pdd_monitor.SearchError("页面异常")
        return [{"title":"万代 MG 测试","price_cny":180}]

    async def wait(delay):
        delays.append(delay)
        await asyncio.sleep(0)

    monkeypatch.setattr(edge,"browser",browser)
    monkeypatch.setattr(edge,"collect",collect)
    monkeypatch.setattr(mgr,"wait_for_browser_recovery",wait)
    monkeypatch.setattr(mgr,"schedule_next_search",lambda *_:None)

    async def scenario():
        job=mgr.trigger_sync("edge_playwright",scope="kit_ids",kit_ids=[kit],platforms=["pdd"],fleet=True)
        for _ in range(100):
            status=sync_service.get_job(job["id"])
            if status["status"]=="waiting_human":break
            await asyncio.sleep(.01)
        assert status["status"]=="waiting_human"
        assert status["processed_items"]==0 and delays==[30,60,120]
        assert len(attempts)==4
        mgr.resume_job(job["id"],account=1)
        await asyncio.wait_for(mgr.active[job["id"]].task,5)
        assert sync_service.get_job(job["id"])["status"]=="completed"
        assert len(attempts)==5
    asyncio.run(scenario())


def test_pdd_platform_busy_preserves_manual_cooldown(kit, monkeypatch):
    identity()
    mgr=sync_service.SyncManager()
    mgr._save_pool_state("pdd",[1],[1])
    settings_service.update_settings({"max_concurrent_accounts":1})
    launches=[]
    delays=[]
    @asynccontextmanager
    async def browser(platform,account,**kwargs):
        launches.append(account)
        yield MagicMock()

    async def collect(*args):
        raise edge.PlatformBusy(reason="业务繁忙")

    async def wait(delay):
        delays.append(delay)

    monkeypatch.setattr(edge,"browser",browser)
    monkeypatch.setattr(edge,"collect",collect)
    monkeypatch.setattr(mgr,"wait_for_browser_recovery",wait)
    monkeypatch.setattr(mgr,"schedule_next_search",lambda *_:None)

    async def scenario():
        job=mgr.trigger_sync("edge_playwright",scope="kit_ids",kit_ids=[kit],platforms=["pdd"],fleet=True)
        for _ in range(100):
            state=sync_service.get_job(job["id"])
            if state["status"]=="waiting_human":break
            await asyncio.sleep(.01)
        assert state["status"]=="waiting_human"
        assert state["scope"]["workers"][0]["state"]=="cooling"
        assert launches==[1] and delays==[]
        task=mgr.active[job["id"]].task
        mgr.cancel_job(job["id"])
        await asyncio.gather(task,return_exceptions=True)
    asyncio.run(scenario())
