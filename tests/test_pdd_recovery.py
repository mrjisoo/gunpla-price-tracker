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


@pytest.mark.parametrize("reason,seconds", [("业务繁忙",600),("HTTP 429",900)])
def test_pdd_account_busy_auto_resumes_without_pausing_other_accounts(kit, db, monkeypatch, reason, seconds):
    from app.services.catalog_service import create_kit
    second=create_kit({
        "slug":"sample-two","code":"T2","grade":"MG","name_zh":"测试2",
        "msrp_jpy":4000,"search_keyword_xianyu":"MG 测试2","search_keyword_pdd":"MG 测试2",
        "match_tokens":["测试2"],
    })["id"]
    identity()
    mgr=sync_service.SyncManager()
    mgr._save_pool_state("pdd",[1,2],[1,2])
    settings_service.update_settings({"max_concurrent_accounts":2})
    seen=[]
    cooldown_requests=[]
    original_hold=mgr.hold

    def short_hold(a,delay,account=None,automatic=False):
        cooldown_requests.append((account,delay,automatic))
        return original_hold(a,.35,account,automatic)

    @asynccontextmanager
    async def browser(platform,account,**kwargs):
        page=MagicMock()
        page._tracker_account=account
        yield page

    async def collect(page,url,*args):
        account=page._tracker_account
        seen.append(account)
        if account==1 and seen.count(1)==1:
            raise edge.PlatformBusy(seconds=seconds,platform_wide=False,reason=reason)
        return [{"title":"万代 MG 测试 测试2","price_cny":180}]

    monkeypatch.setattr(edge,"browser",browser)
    monkeypatch.setattr(edge,"collect",collect)
    monkeypatch.setattr(mgr,"hold",short_hold)
    monkeypatch.setattr(mgr,"schedule_next_search",lambda *_:None)

    async def scenario():
        job=mgr.trigger_sync("edge_playwright",scope="kit_ids",kit_ids=[kit,second],platforms=["pdd"],fleet=True)
        active=mgr.active[job["id"]]
        for _ in range(100):
            state=sync_service.get_job(job["id"])
            workers={w["account"]:w for w in state["scope"].get("workers",[])}
            if workers.get(1,{}).get("state")=="auto_cooling" and workers.get(2,{}).get("done")==1:
                break
            await asyncio.sleep(.003)
        assert workers[1]["state"]=="auto_cooling"
        assert workers[2]["done"]==1
        assert state["status"]=="running" and active.gate.is_set()
        assert mgr.cooldown_is_automatic(1)
        assert mgr.available_capacity("pdd")==1
        assert cooldown_requests==[(1,seconds,True)]
        assert seen==[1,2]
        await asyncio.wait_for(active.task,5)
        final=sync_service.get_job(job["id"])
        assert final["status"]=="completed" and final["processed_items"]==2
        assert seen==[1,2,1]
        assert db.execute("SELECT count(*) FROM fleet_outbox").fetchone()[0]==2
    asyncio.run(scenario())


def test_automatic_account_cooldown_survives_restart(kit, monkeypatch):
    identity()
    mgr=sync_service.SyncManager()
    mgr._save_pool_state("pdd",[1],[1])
    settings_service.update_settings({"max_concurrent_accounts":1})
    mgr.hold(sync_service.Active("auto"),.2,account=1,automatic=True)
    mgr=sync_service.SyncManager()
    launches=[]
    @asynccontextmanager
    async def browser(platform,account,**kwargs):
        launches.append(account)
        yield MagicMock()
    async def collect(*args):
        return [{"title":"万代 MG 测试","price_cny":180}]
    monkeypatch.setattr(edge,"browser",browser)
    monkeypatch.setattr(edge,"collect",collect)
    monkeypatch.setattr(mgr,"schedule_next_search",lambda *_:None)
    async def scenario():
        job=mgr.trigger_sync("edge_playwright",scope="kit_ids",kit_ids=[kit],platforms=["pdd"],fleet=True)
        active=mgr.active[job["id"]]
        for _ in range(50):
            state=sync_service.get_job(job["id"])
            if state["scope"].get("workers") and state["scope"]["workers"][0]["state"]=="auto_cooling":break
            await asyncio.sleep(.002)
        assert state["scope"]["workers"][0]["state"]=="auto_cooling"
        assert launches==[]
        await asyncio.wait_for(active.task,5)
        assert launches==[1]
        assert sync_service.get_job(job["id"])["status"]=="completed"
    asyncio.run(scenario())
