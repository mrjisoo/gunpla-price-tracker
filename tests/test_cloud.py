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
            assert (await client.get("/api/market")).json()["models"][0]["latest"] == {}
            ingest_listings(kit, "xianyu", [{"title": "测试 #1", "price_cny": 180,
                                             "seller_name": "private-seller",
                                             "item_url": "https://www.goofish.com/item?id=12345&tracking=secret"}])
            await pub.publish(client)
            await pub.publish(client)
            assert pub.known == (await client.get("/api/publication")).json()
    asyncio.run(sync())
    response = cloud.get("/api/market")
    assert "private-seller" not in response.text
    assert response.json()["models"][0]["latest"]["xianyu"]["price"] == 180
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
