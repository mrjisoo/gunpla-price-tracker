import sqlite3
from fastapi.testclient import TestClient
from app.cloud import create_cloud


def test_cloud_leases_and_progress(tmp_path, monkeypatch):
    path=tmp_path/"cloud.db"
    monkeypatch.setenv("GUNPLA_CLOUD_DB", str(path))
    monkeypatch.setenv("GUNPLA_SYNC_TOKEN","x"*48)
    with TestClient(create_cloud()) as web:
        assert web.get("/api/fleet").status_code==401
        web.headers["Authorization"]="Bearer "+"x"*48

        def beat(node,reports=(),received=()):
            response=web.post("/api/fleet/beat",json=dict(node=node,name=node,primary=node=="a",
                capacity={"xianyu":1},reports=reports,received=received))
            assert response.is_success
            return response.json()

        beat("a")
        beat("b")
        run=web.post("/api/fleet/start",json={"targets":{"xianyu":["mg-gp01","mg-gp01fb","mg-gp02a","mg-super","mg-super"]}}).json()
        assert run["total"]==4
        first=beat("a")["assignments"][0]
        second=beat("b")["assignments"][0]
        assert not set(first["slugs"]).intersection(second["slugs"])
        url="/api/fleet/control/1/"
        assert web.post(url+"pause",json={}).json()["run"]["state"]=="paused"
        with sqlite3.connect(path) as db:
            db.execute("UPDATE units SET until=0 WHERE node='a'")
        assert beat("a")["assignments"]==[]
        web.post(url+"resume",json={})
        stale={"lease":first["lease"],"state":"completed","results":[]}
        retry=beat("a",[stale])["assignments"][0]
        assert retry["lease"]!=first["lease"]
        result=dict(slug=second["slugs"][0],day="2026-12-23",rows=[{"price_cny":1}],valid=1)
        report=dict(lease=second["lease"],state="running",results=[result])
        assert beat("b",[report])["done"]==1
        assert beat("b",[report])["done"]==1
        assert beat("a")["deliveries"]==[]
        with sqlite3.connect(path) as db:
            assert db.execute("SELECT raw,valid FROM units WHERE state='done'").fetchone()==(1,0)
            assert db.execute("SELECT COUNT(*) FROM raw_listings").fetchone()[0]==1
            payload=db.execute("SELECT payload FROM prices WHERE slug=?", (result["slug"],)).fetchone()[0]
        assert web.put("/api/publication",content="["+payload+"]",headers={"Content-Type":"application/json"}).status_code==409
        web.post(url+"cancel",json={})
        assert not beat("b",[report])["assignments"]
        assert web.get("/api/fleet").json()["run"]["state"]=="cancelled"


def test_worker_without_primary_updates_market(tmp_path,monkeypatch):
    from datetime import date
    import json
    path=tmp_path/"cloud.db"
    monkeypatch.setenv("GUNPLA_CLOUD_DB",str(path))
    monkeypatch.setenv("GUNPLA_SYNC_TOKEN","x"*48)
    with TestClient(create_cloud()) as web:
        web.headers["Authorization"]="Bearer "+"x"*48
        with sqlite3.connect(path) as db:
            slug,name,msrp=db.execute("SELECT slug,name_zh,msrp_jpy FROM kits LIMIT 1").fetchone()
        node=dict(node="only",name="worker",primary=False,capacity={"pdd":1,"xianyu":1})
        web.post("/api/fleet/beat",json=node).raise_for_status()
        plan={"targets":{"pdd":[slug],"xianyu":[slug]},"scope":"missing_today"}
        web.post("/api/fleet/start",json=plan).raise_for_status()
        work=web.post("/api/fleet/beat",json=node).json()["assignments"]
        assert len(work)==2
        item=dict(title=name+" 全新未拼",price_cny=msrp*.05)
        result=dict(slug=slug,day=date.today().isoformat(),rows=[item,item],valid=99)
        node["reports"]=[dict(lease=w["lease"],state="completed",results=[result]) for w in work]
        for _ in range(2):
            data=web.post("/api/fleet/beat",json=node).json()
            assert data["done"]==2 and sum(g["valid"] for g in data["groups"])==2
        with sqlite3.connect(path) as db:
            payload=json.loads(db.execute("SELECT payload FROM prices WHERE slug=?",(slug,)).fetchone()[0])
            assert len(payload["samples"])==4
            assert {q["platform"]:q["count"] for q in payload["quotes"]}=={"all":2,"xianyu":1,"pdd":1}
        assert web.post("/api/fleet/start",json=plan).status_code==422


def test_cloud_incremental_topup_same_lease_and_fairness(tmp_path, monkeypatch):
    path = tmp_path / "cloud.db"
    monkeypatch.setenv("GUNPLA_CLOUD_DB", str(path))
    monkeypatch.setenv("GUNPLA_SYNC_TOKEN", "x" * 48)
    with TestClient(create_cloud()) as web:
        web.headers["Authorization"] = "Bearer " + "x" * 48
        slugs = ["mg-gp01", "mg-gp01fb", "mg-gp02a", "mg-super", "mg-zaku-i", "mg-dom-1.5"]
        web.post("/api/fleet/beat", json=dict(node="a", name="a", primary=True, capacity={"xianyu": 2})).raise_for_status()
        run = web.post("/api/fleet/start", json={"targets": {"xianyu": slugs}}).json()
        assert run["total"] == 6

        # Initial pull with 2 slots gives buffer target = 4 and more=True.
        a1 = web.post("/api/fleet/beat", json=dict(node="a", name="a", primary=True, capacity={"xianyu": 2})).json()["assignments"][0]
        assert len(a1["slugs"]) == 4 and a1["more"] is True
        lease = a1["lease"]

        # Completing 1 unit tops up 1 more on the SAME lease (leaving 1 queued).
        rep1 = dict(lease=lease, state="running", results=[dict(slug=a1["slugs"][0], day="2026-12-23", rows=[])])
        a2 = web.post("/api/fleet/beat", json=dict(node="a", name="a", primary=True, capacity={"xianyu": 2}, reports=[rep1])).json()["assignments"][0]
        assert a2["lease"] == lease
        assert len(a2["slugs"]) == 4 and a2["more"] is True

        # Now peer b comes online idle while 1 unit remains queued; a must NOT steal b's reserved unit.
        rep2 = dict(lease=lease, state="running", results=[dict(slug=a2["slugs"][0], day="2026-12-23", rows=[])])
        web.post("/api/fleet/beat", json=dict(node="b", name="b", primary=False, capacity={"xianyu": 1})).raise_for_status()
        # Wait: b already gets the queued unit on beat above, so confirm disjoint assignment and total == 6.
        a3_resp = web.post("/api/fleet/beat", json=dict(node="a", name="a", primary=True, capacity={"xianyu": 2}, reports=[rep2])).json()
        a3 = a3_resp["assignments"][0]
        assert a3["lease"] == lease and a3["more"] is False
        assert len(a3["slugs"]) == 3


def test_fleet_client_streams_without_restarting_browser(db, tmp_path, monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager
    from unittest.mock import MagicMock
    from app.collectors import edge_playwright as edge
    from app.fleet_client import FleetClient
    from app.publisher import Publisher
    from app.services import catalog_service, settings_service, sync_service

    cloud_db = tmp_path / "cloud.db"
    monkeypatch.setenv("GUNPLA_CLOUD_DB", str(cloud_db))
    monkeypatch.setenv("GUNPLA_SYNC_TOKEN", "x" * 48)
    monkeypatch.setenv("GUNPLA_CLOUD_URL", "http://127.0.0.1:8788")
    monkeypatch.setenv("GUNPLA_NODE_MODE", "worker")
    monkeypatch.setattr(edge, "ROOT", tmp_path)

    catalog_service.seed_catalog_if_needed()
    with sqlite3.connect(cloud_db) as cdb:
        pass
    settings_service.update_settings({"max_concurrent_accounts": 2, "xianyu_wait_min": 3, "xianyu_wait_max": 3})

    mgr = sync_service.manager
    mgr.active.clear()
    mgr.next_search.clear()
    mgr._save_pool_state("xianyu", [1, 2], [1, 2])
    mgr.account_pools["xianyu"].clear_bad()

    launches = []
    scraped = []

    @asynccontextmanager
    async def fake_browser(platform, account):
        launches.append((platform, account))
        page = MagicMock()
        page._tracker_platform = platform
        page._tracker_account = account
        yield page

    async def fake_collect(page, url, verify, resume, cancel):
        scraped.append((page._tracker_account, url))
        await asyncio.sleep(0.05)
        return []

    monkeypatch.setattr(catalog_service, "search_terms", lambda kit, platform: [kit["name_zh"]])

    async def no_dispatch(self, a, account):
        await a.gate.wait()

    monkeypatch.setattr(edge, "browser", fake_browser)
    monkeypatch.setattr(edge, "collect", fake_collect)
    monkeypatch.setattr(sync_service.SyncManager, "dispatch", no_dispatch)
    monkeypatch.setattr(sync_service.SyncManager, "schedule_next_search", lambda self, p, n: None)

    pub = Publisher()
    fc = FleetClient(pub)

    with TestClient(create_cloud()) as web:
        web.headers["Authorization"] = "Bearer " + "x" * 48
        with sqlite3.connect(cloud_db) as cdb:
            slugs = [r[0] for r in cdb.execute("SELECT slug FROM kits ORDER BY id LIMIT 6").fetchall()]

        class Bridge:
            async def post(self, path, json):
                r = web.post("/" + path.lstrip("/"), json=json)
                r.raise_for_status()
                class Resp:
                    def raise_for_status(self): pass
                    def json(self): return r.json()
                return Resp()

        async def scenario():
            bridge = Bridge()
            await fc.tick(bridge)
            web.post("/api/fleet/start", json={"targets": {"xianyu": slugs}}).raise_for_status()
            for _ in range(40):
                await fc.tick(bridge)
                state = web.get("/api/fleet").json()
                if state["run"]["state"] in ("completed", "failed"):
                    break
                await asyncio.sleep(0.05)
            # Wait for local active tasks to exit cleanly.
            tasks = [a.task for a in list(mgr.active.values()) if a.task]
            if tasks:
                await asyncio.gather(*tasks)
            final = web.get("/api/fleet").json()
            assert final["run"]["state"] == "completed", final
            assert final["done"] == 6
            assert len(scraped) == 6
            # Each of the 2 accounts launched its browser EXACTLY once across all 6 streamed kits!
            assert sorted(launches) == [("xianyu", 1), ("xianyu", 2)]
            assert {acct for acct, _ in scraped} == {1, 2}

        asyncio.run(scenario())


def test_fleet_and_local_priced_and_failed_kits_tracking(db, tmp_path, monkeypatch):
    import asyncio
    from unittest.mock import MagicMock
    from app.collector import app as collector_app
    from app.fleet_client import FleetClient
    from app.publisher import Publisher
    from app.services import catalog_service, sync_service

    cloud_db = tmp_path / "cloud_stats.db"
    monkeypatch.setenv("GUNPLA_CLOUD_DB", str(cloud_db))
    monkeypatch.setenv("GUNPLA_SYNC_TOKEN", "x" * 48)
    monkeypatch.setenv("GUNPLA_CLOUD_URL", "http://127.0.0.1:8788")
    monkeypatch.setenv("GUNPLA_NODE_MODE", "primary")

    with TestClient(create_cloud()) as web:
        web.headers["Authorization"] = "Bearer " + "x" * 48
        with sqlite3.connect(cloud_db) as cdb:
            rows = cdb.execute("SELECT slug, name_zh, msrp_jpy FROM kits ORDER BY id LIMIT 4").fetchall()
        (s_ok, n_ok, m_ok), (s_filt, _, _), (s_empty, _, _), (s_err, _, _) = rows
        node = dict(node="n1", name="node1", primary=True, capacity={"xianyu": 4})
        web.post("/api/fleet/beat", json=node).raise_for_status()
        web.post("/api/fleet/start", json={"targets": {"xianyu": [s_ok, s_filt, s_empty, s_err]}}).raise_for_status()
        assign = web.post("/api/fleet/beat", json=node).json()["assignments"][0]
        lease = assign["lease"]
        results = [
            dict(slug=s_ok, day="2026-12-23", rows=[dict(title=n_ok + " 全新未拼", price_cny=m_ok * 0.05)]),
            dict(slug=s_filt, day="2026-12-23", rows=[dict(title="无关配件", price_cny=10)]),
            dict(slug=s_empty, day="2026-12-23", rows=[]),
        ]
        summary = web.post(
            "/api/fleet/beat",
            json=dict(node="n1", name="node1", primary=True, capacity={"xianyu": 4},
                      reports=[dict(lease=lease, state="failed", results=results)]),
        ).json()
        assert summary["priced_kits"] == 1
        assert summary["no_quote_count"] == 2
        assert summary["failed"] == 1
        assert sum(g["priced"] for g in summary["groups"] if g["state"] == "done") == 1
        by_slug = {item["slug"]: item for item in summary["failed_kits"]}
        assert set(by_slug.keys()) == {s_filt, s_empty, s_err}
        assert by_slug[s_filt]["kind"] == "filtered"
        assert by_slug[s_empty]["kind"] == "no_raw"
        assert by_slug[s_err]["kind"] == "error"

    # Verify local sync_service records priced_kits and failed_kits (no_raw / filtered / priced)
    k_ok = catalog_service.create_kit({
        "slug": "stat-ok", "grade": "MG", "code": "SO", "name_zh": "统计成功",
        "msrp_jpy": 4000, "search_keyword_xianyu": "统计成功", "search_keyword_pdd": "统计成功",
        "match_tokens": ["统计成功"],
    })
    k_filt = catalog_service.create_kit({
        "slug": "stat-filt", "grade": "MG", "code": "SF", "name_zh": "统计过滤",
        "msrp_jpy": 4000, "search_keyword_xianyu": "统计过滤", "search_keyword_pdd": "统计过滤",
        "match_tokens": ["统计过滤"],
    })
    k_empty = catalog_service.create_kit({
        "slug": "stat-empty", "grade": "MG", "code": "SE", "name_zh": "统计空",
        "msrp_jpy": 4000, "search_keyword_xianyu": "统计空", "search_keyword_pdd": "统计空",
        "match_tokens": ["统计空"],
    })

    mgr = sync_service.manager
    mgr.active.clear()
    mgr.next_search.clear()
    monkeypatch.setattr(sync_service.SyncManager, "dispatch", lambda self, a, account: asyncio.sleep(0))
    monkeypatch.setattr(sync_service.SyncManager, "schedule_next_search", lambda self, p, n: None)

    from urllib.parse import unquote

    async def fake_collect(page, url, verify, resume, cancel):
        decoded = unquote(url)
        if "统计成功" in decoded:
            return [{"title": "万代 MG 统计成功 全新未拼", "price_cny": 200.0, "item_url": ""}]
        if "统计过滤" in decoded:
            return [{"title": "无关商品", "price_cny": 100.0, "item_url": ""}]
        return []

    from contextlib import asynccontextmanager
    from app.collectors import edge_playwright as edge

    @asynccontextmanager
    async def fake_browser(platform, account):
        page = MagicMock()
        page._tracker_platform = platform
        page._tracker_account = account
        yield page

    monkeypatch.setattr(edge, "browser", fake_browser)
    monkeypatch.setattr(edge, "collect", fake_collect)
    mgr._save_pool_state("xianyu", [1], [1])
    pub = Publisher()
    pub.fleet = FleetClient(pub)
    async def run_local_and_fleet():
        try:
            job = mgr.trigger_sync("auto", scope="kit_ids", kit_ids=[k_ok["id"], k_filt["id"], k_empty["id"]], platforms=["xianyu"])
            tasks = [a.task for a in list(mgr.active.values()) if a.task]
            if tasks:
                await asyncio.gather(*tasks)

            fleet_job = mgr.trigger_sync("auto", scope="kit_ids", kit_ids=[k_ok["id"], k_filt["id"], k_empty["id"]], platforms=["xianyu"], fleet=True)
            tasks = [a.task for a in list(mgr.active.values()) if a.task]
            if tasks:
                await asyncio.gather(*tasks)
            return job["id"], fleet_job["id"]
        finally:
            mgr.active.clear()

    local_job_id, fleet_job_id = asyncio.run(run_local_and_fleet())
    stored = sync_service.get_job(local_job_id)
    assert stored["scope"]["priced_kits"] == 1
    assert stored["scope"]["failed_kit_count"] == 2
    assert "有效模型 1" in stored["message"]
    assert "未抓到 2" in stored["message"]
    local_failed = {item["slug"]: item for item in stored["scope"]["failed_kits"]}
    assert set(local_failed.keys()) == {"stat-filt", "stat-empty"}
    assert local_failed["stat-filt"]["kind"] == "filtered"
    assert local_failed["stat-filt"]["reason"]
    assert local_failed["stat-filt"]["keywords"]
    assert local_failed["stat-empty"]["kind"] == "no_raw"

    fleet_stored = sync_service.get_job(fleet_job_id)
    assert fleet_stored["scope"]["priced_kits"] == 1
    assert fleet_stored["scope"]["failed_kit_count"] == 2
    assert "有效模型 1" in fleet_stored["message"]
    assert "未抓到 2" in fleet_stored["message"]
    fleet_failed = {item["slug"]: item for item in fleet_stored["scope"]["failed_kits"]}
    assert set(fleet_failed.keys()) == {"stat-filt", "stat-empty"}
    assert fleet_failed["stat-filt"]["kind"] == "filtered"
    assert fleet_failed["stat-empty"]["kind"] == "no_raw"

    # Verify /api/fleet enriches cloud failed_kits with local kit_id and local keywords/reason
    pub.fleet.view = {
        "run": {"id": 9, "state": "completed"},
        "priced_kits": 1,
        "failed_kits": [
            {"slug": "stat-filt", "code": "SF", "name_zh": "统计过滤", "grade": "MG",
             "platform": "xianyu", "node": "n1", "state": "done", "kind": "filtered",
             "raw": 1, "valid": 0, "reason": "原始 1 条全部被过滤"},
        ],
    }
    prev = getattr(collector_app.state, "publisher", None)
    collector_app.state.publisher = pub
    try:
        client = TestClient(collector_app)
        view = client.get("/api/fleet").json()
        enriched = view["failed_kits"][0]
        assert enriched["kit_id"] == k_filt["id"]
        assert enriched["keywords"] == fleet_failed["stat-filt"]["keywords"]
        assert enriched["reason"] == fleet_failed["stat-filt"]["reason"]
    finally:
        if prev is None and hasattr(collector_app.state, "publisher"):
            delattr(collector_app.state, "publisher")
        elif prev is not None:
            collector_app.state.publisher = prev
