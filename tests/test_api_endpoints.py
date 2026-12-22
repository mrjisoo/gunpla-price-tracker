import time
from contextlib import asynccontextmanager
from datetime import date, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from app.collectors import edge_playwright as edge, pdd_ddk, third_party_api
from app.main import app
from app.services import fx_service, pricing_engine
from app.services.sync_service import manager


@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.setenv("GUNPLA_SKIP_STARTUP_FX", "1")
    with TestClient(app) as session:
        yield session


def wait_job(client, status):
    for _ in range(200):
        job = client.get("/api/sync/jobs").json()[0]
        if job["status"] == status:
            return job
        time.sleep(.01)
    pytest.fail(str(job))


def test_fx(client, monkeypatch):
    assert client.get("/").is_success
    assert client.get("/api/overview").json()["total_kits"] >= 230
    assert client.get("/api/fx/latest").json()["source"] == "fallback"
    monkeypatch.setattr(httpx, "get", lambda url, **kw: httpx.Response(
        200, request=httpx.Request("GET", url), json={"rates": {"CNY": .045}}))
    assert client.post("/api/fx/refresh").json()["suan_rate"] == 4.5
    path = "/api/fx/override"
    assert client.post(path, json={"suan_rate": 4}).json()["jpy_to_cny"] == .04
    assert client.get("/api/fx/latest").json()["history"][0]["source"] == "manual"
    assert client.post(path, json={"clear": True}).json()["suan_rate"] == 4.5
    assert client.post("/api/sync/trigger", json={"mode":"fx_only"}).is_success
    assert wait_job(client, "completed")["processed_items"] == 1


def test_crud(client):
    data = dict(slug="new", code="CUSTOM", grade="MG", name_zh="自定义", msrp_jpy=4000,
                search_keyword_xianyu="试验", search_keyword_pdd="试验")
    key = client.post("/api/kits", json=data).json()["id"]
    path = f"/api/kits/{key}"
    assert client.post("/api/kits", json=data).status_code == 409
    assert client.patch(path, json={"is_watchlist": True, "target_suan": 5}).is_success
    for age, price in [(2, 190), (0, 160)]:
        day = (date.today()-timedelta(days=age)).isoformat()
        assert client.post("/api/ingest/manual", json=dict(kit_id=key, platform="pdd",
                           capture_date=day, price_cny=price)).json()["valid_count"] == 1
    query = "/api/kits?grade=MG&watchlist_only=true&buy_only=true&priced_only=true&q=custom&platform=pdd&metric=min"
    row, = client.get(query).json()
    assert row["price_delta_7d"] == -30
    kits = client.get("/api/kits?sort=msrp_desc").json()
    assert kits[0]["msrp_jpy"] == max(k["msrp_jpy"] for k in kits)
    trend = client.get(path+"/trend?days=3").json()
    assert trend["target_suan"] == 5 and trend["pdd"]["min_price"] == [190, None, 160]
    assert trend["all"]["low_cluster_suan"] == [4.75, None, 4]
    assert trend["xianyu"]["valid_count"] == [0]*3
    assert client.get(path+"/samples?date="+trend["dates"][0]).json()["valid"][0]["price_cny"] == 190
    assert client.post(path+"/reaggregate").json()["price_cny"] == 160
    queue = client.get("/api/sync/extension-queue").json()
    assert len(queue) == 1 and queue[0]["id"] == key
    item, = [row for row in queue if row["id"] == key]
    assert item["last_snapshot_date"] == day and item["pdd_url"].endswith(f"#gunpla_kit_id={key}")
    assert client.delete(path).is_success
    assert client.get(path).status_code == 404


def test_ingestion(client):
    key = client.get("/api/kits?q=mg-freedom-2-0").json()[0]["id"]
    url = "/api/ingest/browser-extension"
    for identity, title in [({"kit_id":key}, "MG 自由2.0 全新未拼"), ({"query":"MG 自由2.0"}, "强袭自由2.0 全新未拼")]:
        result = client.post(url, json=identity | dict(platform="xianyu",
                             listings=[dict(title=title, price_cny=185)])).json()
        assert result["matched_kit"]["id"] == key
    assert result["filtered_count"] == 1
    assert client.post("/api/ingest/text", json=dict(kit_id=key, text="未知 186\n定金 190\n未知 1",
                       skip_title_match=True)).json()["imported"] == 3
    csv = "kit_slug,price,platform\nmg-freedom-2-0,199,pdd"
    assert client.post("/api/ingest/batch?skip_title_match=true",
                       files={"file":("a.csv", csv)}).json()["imported"] == 1
    assert client.post("/api/settings/reaggregate-all").is_success
    samples = client.get(f"/api/kits/{key}/samples").json()
    assert [r["price_cny"] for r in samples["valid"]] == [185,186,199]
    assert [r["in_low_cluster"] for r in samples["valid"]] == [True,True,False]
    assert len(samples["filtered"]) == 3 and all(r["filter_reason"] for r in samples["filtered"])
    payload = [dict(kit_id=key, price=190), dict(kit_code="RG-01", price=110)]
    assert client.post("/api/ingest/batch", json=payload).json()["imported"] == 2
    assert client.post("/api/ingest/batch", json=payload+[dict(kit_id=99999, price=10)]).status_code == 404
    assert len(client.get(f"/api/kits/{key}/samples").json()["filtered"]) == 4


def test_settings(client):
    path = "/api/settings"
    assert "app_settings" not in client.get(path).json()["blacklist_keywords"]
    result = client.put(path, json={"pdd_client_secret":"hidden"}).json()
    assert result["pdd_client_secret"] == ""
    result["schedule_time"] = "17:31"
    assert client.put(path, json=result).json()["pdd_client_secret_configured"]
    assert "hidden" not in client.get(path).text
    assert "17" in str(manager.scheduler.get_job("daily").trigger)
    assert not client.put(path, json={"clear_pdd_client_secret":True}).json()["pdd_client_secret_configured"]


def test_gateway_settings(client):
    path = "/api/settings"
    assert client.get(path).json()["daily_edge_enabled"] is False
    result = client.put(path, json=dict(third_party_api_secret="hidden", daily_edge_enabled=True)).json()
    for response in (result, client.put(path, json=result).json(), client.get(path).json()):
        assert response["third_party_api_secret"] == ""
        assert response["third_party_api_secret_configured"] and response["daily_edge_enabled"]
    assert not client.put(path, json={"clear_third_party_api_secret": True}).json()[
        "third_party_api_secret_configured"]


def test_login_wizard(client, monkeypatch, tmp_path):
    monkeypatch.setattr("app.api.settings.ROOT", tmp_path)
    async def mock_login(resume, cancel, platform="xianyu"):
        await edge.wait_for_human(resume, cancel)
    monkeypatch.setattr(edge, "open_login_session", mock_login)
    overview = client.get("/api/overview").json()
    assert not overview["configured_sources"]["edge_profile_ready"]
    assert sum(overview["grade_counts"].values()) == overview["total_kits"]
    assert overview["watchlist_count"] == 0
    assert overview["extension_path"].endswith("extension")
    job = client.post("/api/sync/open-login").json()
    assert job["status"] == "waiting_human" and job["total_items"] == 1
    assert client.post("/api/sync/open-login").status_code == 409
    assert client.post("/api/sync/trigger", json={"mode": "auto", "scope": "unpriced"}).status_code == 409
    assert client.post(f"/api/sync/jobs/{job['id']}/resume").is_success
    assert wait_job(client, "completed")["processed_items"] == 1
    assert client.get("/api/overview").json()["configured_sources"]["edge_profile_ready"]
    assert "_edge_profile_ready" not in client.get("/api/settings").json()


def test_auto_on_open(client, monkeypatch):
    # Not bound yet -> skipped cleanly
    res = client.post("/api/sync/auto-on-open").json()
    assert res == {"triggered": False, "reason": "not_bound"}
    client.put("/api/settings", json=dict(third_party_api_key="k", third_party_api_secret="s"))
    # Empty watchlist -> never scrapes unstarred kits!
    assert client.post("/api/sync/auto-on-open").json() == {"triggered": False, "reason": "empty_watchlist"}
    # Star 2 kits explicitly and pre-populate 1 today
    kits = client.get("/api/kits").json()[:2]
    for k in kits:
        client.patch(f"/api/kits/{k['id']}", json={"is_watchlist": True})
    client.post("/api/ingest/manual", json=dict(kit_id=kits[0]["id"], platform="xianyu", price_cny=185))

    async def fake_fetch(kit, platform, settings, client):
        return [dict(title=kit["name_zh"] + " 全新未拼", price_cny=round(kit["msrp_jpy"] * 0.04, 2))]

    monkeypatch.setattr(third_party_api, "fetch_kit_listings", fake_fetch)
    started = client.post("/api/sync/auto-on-open").json()
    assert started["triggered"] is True and started["count"] == 1
    assert wait_job(client, "completed")["processed_items"] == 1
    # Second open same day -> up_to_date, no duplicate sync!
    assert client.post("/api/sync/auto-on-open").json() == {"triggered": False, "reason": "up_to_date"}
    # Disabled toggle -> disabled
    client.put("/api/settings", json={"auto_sync_on_open": False})
    assert client.post("/api/sync/auto-on-open").json() == {"triggered": False, "reason": "disabled"}


@pytest.mark.parametrize("mode,gateway", [("auto", True), ("auto", False), ("daily_all", False)])
def test_auto_routes(client, monkeypatch, mode, gateway):
    key = client.get("/api/kits?q=mg-freedom-2-0").json()[0]["id"]
    if mode == "daily_all":
        client.patch(f"/api/kits/{key}", json={"is_watchlist": True})
    config = dict(pdd_client_id="a", pdd_client_secret="b", pdd_pid="c", daily_edge_enabled=True)
    if gateway:
        config.update(third_party_api_key="k", third_party_api_secret="s")
    client.put("/api/settings", json=config)

    @asynccontextmanager
    async def browser():
        yield None

    async def collect(page, url, *args):
        assert "goofish.com" in url
        return [dict(title="MG 自由2.0 全新未拼", price_cny=185)]

    async def fetch(kit, settings, client):
        return [dict(title="MG 自由2.0 全新未拼", price_cny=190)]

    async def both(kit, platform, settings, client):
        return [dict(title="MG 自由2.0 全新未拼", price_cny=185 if platform == "xianyu" else 190)]

    monkeypatch.setattr(edge, "browser", browser)
    monkeypatch.setattr(edge, "collect", collect)
    monkeypatch.setattr(fx_service, "refresh_rate", fx_service.get_latest_rate)
    monkeypatch.setattr(pdd_ddk, "fetch_kit_listings", fetch)
    monkeypatch.setattr(third_party_api, "fetch_kit_listings", both)
    job = client.post("/api/sync/trigger", json=dict(mode=mode, scope="kit_ids", kit_ids=[key])).json()
    assert wait_job(client, "completed")["processed_items"] == job["total_items"] == 2 + (mode == "daily_all")
    kit = client.get(f"/api/kits/{key}").json()
    assert [kit[p]["min_price_cny"] for p in ("xianyu", "pdd")] == [185, 190]
    samples = client.get(f"/api/kits/{key}/samples").json()["valid"]
    assert [r["source_method"] for r in samples] == (
        ["third_party_api"] * 2 if gateway else ["edge_playwright", "pdd_ddk"])


def test_empty_watchlist_and_unpriced_scopes(client, db, monkeypatch):
    db.execute("UPDATE kits SET is_watchlist=0")
    db.commit()
    client.put("/api/settings", json=dict(third_party_api_key="k", third_party_api_secret="s"))

    async def fetch(kit, platform, settings, client):
        return [dict(title=kit["name_zh"] + " 全新未拼", price_cny=round(kit["msrp_jpy"] * 0.04, 2))]

    monkeypatch.setattr(third_party_api, "fetch_kit_listings", fetch)
    # Empty watchlist MUST NOT silently scrape unstarred kits!
    resp = client.post("/api/sync/trigger", json=dict(mode="auto", scope="watchlist"))
    assert resp.status_code == 409 and "关注清单为空" in resp.json()["detail"]
    # Test missing_today & unpriced skip already-captured kits (limit to PG so test stays fast)
    pg_kits = client.get("/api/kits?grade=PG").json()
    first = pg_kits[0]["id"]
    client.post("/api/ingest/manual", json=dict(kit_id=first, platform="xianyu", price_cny=600))
    # unpriced on PG should skip `first` (has xianyu price) -> len(pg_kits) - 1
    job = client.post(
        "/api/sync/trigger",
        json=dict(mode="auto", scope="unpriced", grade="PG", platforms=["xianyu"]),
    ).json()
    assert job["total_items"] == len(pg_kits) - 1
    assert wait_job(client, "completed")["processed_items"] == len(pg_kits) - 1
    # Now every PG kit was captured today -> missing_today on PG returns 0 (409 没有符合条件的模型)
    done_resp = client.post(
        "/api/sync/trigger",
        json=dict(mode="auto", scope="missing_today", grade="PG", platforms=["xianyu"]),
    )
    assert done_resp.status_code == 409 and "没有符合条件的模型" in done_resp.json()["detail"]


def test_demo(client):
    key = client.get("/api/kits?q=RG-01").json()[0]["id"]
    client.post("/api/ingest/manual", json=dict(kit_id=key, price_cny=128))
    assert client.post("/api/demo/load").json()["kits"] > 0
    assert len(client.get(f"/api/kits/{key}/trend?days=all").json()["dates"]) == 30
    assert client.post("/api/demo/clear").json()["removed"] > 0
    row, = client.get(f"/api/kits/{key}/samples").json()["valid"]
    assert row["source_method"] == "manual" and row["price_cny"] == 128


def test_edge(client, monkeypatch):
    @asynccontextmanager
    async def browser():
        yield None

    async def collect(page, url, waiting, resume, cancel):
        for _ in range(2):
            resume.clear()
            waiting(edge.PROMPT)
            await edge.wait_for_human(resume, cancel)
        return []

    monkeypatch.setattr(edge, "browser", browser)
    monkeypatch.setattr(edge, "collect", collect)
    data = dict(mode="edge_playwright", scope="kit_ids", kit_ids=[1], platforms=["pdd"])
    job = client.post("/api/sync/trigger", json=data).json()
    path = "/api/sync/jobs/"+job["id"]
    wait_job(client, "waiting_human")
    assert client.post("/api/sync/trigger", json=data).status_code == 409
    assert client.post(path+"/resume").json()["status"] == "running"
    wait_job(client, "waiting_human")
    assert client.post(path+"/cancel").json()["status"] == "cancelled"


def test_daily(client, monkeypatch):
    async def fetch(kit, settings, client):
        return [dict(title=kit["name_zh"], price_cny=kit["msrp_jpy"]*.04)]

    monkeypatch.setattr(pdd_ddk, "fetch_kit_listings", fetch)
    monkeypatch.setattr(fx_service, "refresh_rate", fx_service.get_latest_rate)
    client.put("/api/settings", json=dict(pdd_client_id="a", pdd_client_secret="b", pdd_pid="c"))
    client.patch("/api/kits/1", json=dict(is_watchlist=True))
    client.post("/api/sync/trigger", json={"mode":"daily_all"})
    assert wait_job(client,"completed")["processed_items"] == 2  # FX + the 1 explicitly starred kit
    assert client.get("/api/kits/1").json()["suan"] == 4


def test_startup_cache_and_cors(db, monkeypatch):
    calls = []
    monkeypatch.delenv("GUNPLA_SKIP_STARTUP_FX", raising=False)

    def refresh():
        calls.append(1)
        return fx_service.set_manual_override(4.3)

    monkeypatch.setattr(fx_service, "refresh_rate", refresh)
    for _ in range(2):
        with TestClient(app) as session:
            for origin in ("chrome-extension://abc", "edge-extension://xyz", "http://localhost:8787"):
                response = session.get("/api/fx/latest", headers={"Origin": origin})
                assert response.headers["access-control-allow-origin"] == origin
                assert response.json()["suan_rate"] == 4.3
    assert calls == [1]


def test_daily_ddk_failure_still_updates_signals(client, monkeypatch):
    async def fail(*args):
        raise RuntimeError("??????????")

    refreshed = []
    monkeypatch.setattr(pdd_ddk, "fetch_kit_listings", fail)
    monkeypatch.setattr(fx_service, "refresh_rate", fx_service.get_latest_rate)
    monkeypatch.setattr(pricing_engine, "reaggregate_all", lambda: refreshed.append(True))
    client.put("/api/settings", json=dict(pdd_client_id="a", pdd_client_secret="b", pdd_pid="c"))
    client.post("/api/sync/trigger", json=dict(mode="daily_all", scope="kit_ids", kit_ids=[1]))
    assert "??????" in wait_job(client, "failed")["message"]
    assert refreshed == [True]
