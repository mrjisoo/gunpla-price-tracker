import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from app.cloud import create_cloud
from app.publisher import Publisher
from app.services.pricing_engine import ingest_listings


@pytest.fixture
def cloud(monkeypatch, tmp_path):
    monkeypatch.setenv("GUNPLA_CLOUD_DB", str(tmp_path / "remote.db"))
    monkeypatch.setenv("GUNPLA_SYNC_TOKEN", "x" * 48)
    monkeypatch.setenv("GUNPLA_CLOUD_URL", "https://cloud.test")
    with TestClient(create_cloud()) as client:
        yield client


def test_roles_and_token(cloud, monkeypatch):
    for endpoint in ("settings", "sync/jobs", "sync/accounts", "ingest/export"):
        assert cloud.get("/api/" + endpoint).status_code == 404
    assert cloud.get("/static/app.js").status_code == 200
    assert cloud.get("/static/styles.css").status_code == 200
    assert 'data-role="cloud"' in cloud.get("/").text
    assert cloud.get("/api/publication").status_code == 401
    assert cloud.put("/api/publication", json=[]).status_code == 401
    assert cloud.put("/api/watch", json={"slug": "sample", "enabled": True}).status_code == 401
    monkeypatch.setenv("GUNPLA_CLOUD_URL", "http://cloud.test")
    with pytest.raises(RuntimeError):
        Publisher()
    monkeypatch.delenv("GUNPLA_SYNC_TOKEN")
    with pytest.raises(RuntimeError):
        create_cloud()


def test_publish_and_watch(cloud, kit):
    async def sync():
        pub = Publisher()
        transport = httpx.ASGITransport(app=cloud.app)
        async with httpx.AsyncClient(transport=transport, base_url=pub.url,
                                     headers={"Authorization": "Bearer " + pub.token}) as client:
            await pub.publish(client)
            assert next(m for m in (await client.get("/api/market")).json()["models"] if m["slug"]=="sample")["latest"] == {}
            ingest_listings(kit, "xianyu", [{"title": "测试 #1", "price_cny": 180,
                                             "seller_name": "private-seller",
                                             "item_url": "https://www.goofish.com/item?id=12345&tracking=secret"}])
            await pub.publish(client)
            await pub.publish(client)
            assert pub.known == (await client.get("/api/publication")).json()
    asyncio.run(sync())
    response = cloud.get("/api/market")
    assert "private-seller" not in response.text
    assert next(m for m in response.json()["models"] if m["slug"]=="sample")["latest"]["xianyu"]["price"] == 180
    assert len(cloud.get("/api/history?slug=sample").json()) == 2
    overview = cloud.get("/api/overview").json()
    assert overview["priced_kits"] == 1
    row = cloud.get("/api/kits?metric=min").json()[0]
    assert row["price_cny"] == 180
    key = row["id"]
    detail = cloud.get(f"/api/kits/{key}").json()
    assert detail["xianyu_links"][0]["item_url"] == "https://www.goofish.com/item?id=12345"
    trend = cloud.get(f"/api/kits/{key}/trend?days=14").json()
    assert len(trend["dates"]) == 14 and trend["xianyu"]["min_price"][-1] == 180
    samples = cloud.get(f"/api/kits/{key}/samples").json()
    assert len(samples["valid"]) == 1
    assert cloud.delete(f"/api/kits/{key}/samples/1").status_code in (403,404,405)
    assert cloud.get(f"/api/kits/{key}/samples").json() == samples
    alice = {"name": "alice", "password": "tester-12345"}
    bob = dict(alice, name="bob")
    assert cloud.post("/api/register", json=alice).status_code == 200
    assert cloud.put("/api/watch", json={"slug":"sample", "enabled":True}).is_success
    assert cloud.get("/api/market").json()["stars"] == ["sample"]
    assert cloud.post("/api/logout", json={}).is_success
    assert cloud.get("/api/market").json()["name"] is None
    assert cloud.post("/api/register", json=bob).is_success
    assert cloud.get("/api/market").json()["stars"] == []
    assert cloud.post("/api/login", json=alice).is_success
    assert cloud.get("/api/market").json()["stars"] == ["sample"]
    assert cloud.put("/api/watch", json={"slug":"sample", "enabled":False}).is_success
    assert cloud.get("/api/market").json()["stars"] == []


def test_cache_and_invalid_password(cloud):
    etag = cloud.get("/api/market").headers["etag"]
    headers = {"If-None-Match": etag}
    assert cloud.get("/api/market", headers=headers).status_code == 304
    failed = cloud.post("/api/register", json={"name": "test", "password": "tiny"})
    assert failed.status_code == 422 and "tiny" not in failed.text
    assert cloud.post("/api/register", json={"name": "test", "password": "long-password"}).is_success
    assert cloud.get("/api/market", headers=headers).status_code == 200


def test_collector_sample_deletion_syncs_to_cloud_even_when_cloud_owned(cloud, db, monkeypatch):
    from datetime import date
    import sqlite3
    from app.db import transaction
    from app.publisher import record_sample_deletion
    from app.services import catalog_service

    monkeypatch.setenv("GUNPLA_CLOUD_URL", "https://cloud.test")
    monkeypatch.setenv("GUNPLA_SYNC_TOKEN", "x" * 48)

    # Unauthenticated delete-samples endpoint is rejected.
    assert cloud.post("/api/publication/delete-samples", json=[]).status_code == 401

    catalog_service.seed_catalog_if_needed()
    with transaction(write=False) as ldb:
        slug, name, msrp = ldb.execute(
            "SELECT slug, name_zh, msrp_jpy FROM kits WHERE edition_type='regular' LIMIT 1"
        ).fetchone()
    today = date.today().isoformat()
    p1 = round(msrp * 0.04, 2)
    p2 = round(msrp * 0.05, 2)
    rows = [
        {"title": f"{name} 全新未拼 A", "price_cny": p1, "seller_name": "s1", "item_url": "https://www.goofish.com/item?id=101"},
        {"title": f"{name} 全新未拼 B", "price_cny": p2, "seller_name": "s2", "item_url": "https://www.goofish.com/item?id=102"},
    ]

    # Push via fleet so the model becomes cloud_owned.
    auth = {"Authorization": "Bearer " + "x" * 48}
    cloud.post("/api/fleet/beat", headers=auth, json={"node": "w1", "name": "w1", "primary": False, "capacity": {"xianyu": 1}}).raise_for_status()
    cloud.post("/api/fleet/start", headers=auth, json={"targets": {"xianyu": [slug]}}).raise_for_status()
    work = cloud.post("/api/fleet/beat", headers=auth, json={"node": "w1", "name": "w1", "primary": False, "capacity": {"xianyu": 1}}).json()["assignments"][0]
    cloud.post(
        "/api/fleet/beat",
        headers=auth,
        json={
            "node": "w1",
            "name": "w1",
            "primary": False,
            "capacity": {"xianyu": 1},
            "reports": [{"lease": work["lease"], "state": "completed", "results": [{"slug": slug, "day": today, "rows": rows}]}],
        },
    ).raise_for_status()

    # Verify cloud has 2 valid samples and mean price (mainstream for n=2).
    assert cloud.get("/api/overview").json()["priced_kits"] == 1
    kit_row = cloud.get("/api/kits?priced_only=true").json()[0]
    assert kit_row["price_cny"] == round((p1 + p2) / 2, 2)
    cloud_kit_id = kit_row["id"]
    assert len(cloud.get(f"/api/kits/{cloud_kit_id}/samples").json()["valid"]) == 2

    async def flush_with_bridge(pub):
        transport = httpx.ASGITransport(app=cloud.app)
        async with httpx.AsyncClient(
            transport=transport, base_url=pub.url, headers=auth
        ) as client:
            return await pub.flush_deletions(client)

    pub = Publisher()

    # Delete first sample (p1) via local deletion queue and flush.
    with transaction() as ldb:
        record_sample_deletion(
            ldb, slug, "xianyu", today, rows[0]["title"], p1, "s1",
            "https://www.goofish.com/item?id=101&utm=tracking",
        )
    assert asyncio.run(flush_with_bridge(pub)) is True
    with transaction(write=False) as ldb:
        assert ldb.execute("SELECT count(*) FROM sample_deletions").fetchone()[0] == 0

    kit_after_1 = cloud.get("/api/kits?priced_only=true").json()[0]
    assert kit_after_1["price_cny"] == p2
    assert len(cloud.get(f"/api/kits/{cloud_kit_id}/samples").json()["valid"]) == 1

    # Delete second (last) sample (p2): cloud clears day's price and samples.
    with transaction() as ldb:
        record_sample_deletion(
            ldb, slug, "xianyu", today, rows[1]["title"], p2, "s2",
            "https://www.goofish.com/item?id=102",
        )
    assert asyncio.run(flush_with_bridge(pub)) is True
    assert cloud.get("/api/overview").json()["priced_kits"] == 0
    assert cloud.get(f"/api/kits/{cloud_kit_id}/samples").json()["valid"] == []

    # Re-sending the same deletion is idempotent.
    assert cloud.post("/api/publication/delete-samples", headers=auth, json=[{
        "slug": slug, "platform": "xianyu", "capture_date": today,
        "title": rows[1]["title"], "price_cny": p2, "seller_name": "s2",
        "item_url": "https://www.goofish.com/item?id=102",
    }]).json() == {"deleted": 0}
