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


def test_empty_snapshot_keeps_previous_price_and_legacy_condition_tag(cloud, kit):
    from datetime import date, timedelta
    import json
    from app.db import transaction
    from app.publisher import public_item_url
    from app import cloud_pricing, fleet
    from app.public_data import ModelPrice, PublicSample, Quote

    assert public_item_url("https://mobile.yangkeduo.com/goods.html?goods_id=12345", "pdd") == ""
    assert public_item_url("https://www.goofish.com/item?id=12345&x=1", "xianyu") == "https://www.goofish.com/item?id=12345"

    today = date.today()
    yesterday = today - timedelta(days=1)
    auth = {"Authorization": "Bearer " + "x" * 48}
    slug = "mg-freedom-2-0"
    model = ModelPrice(
        slug=slug,
        grade="MG",
        edition_type="regular",
        code="MG-FREEDOM-2",
        name_zh="MG 自由高达 2.0",
        name_en="MG Freedom Gundam Ver. 2.0",
        series="SEED",
        msrp_jpy=4500,
        metric="mainstream",
        quotes=[
            Quote(platform="all", day=yesterday, updated_at=f"{yesterday}T12:00:00+08:00",
                  price=200.0, minimum=200.0, mainstream=200.0, low_cluster=200.0,
                  fx_suan=4.5, count=1, signal="WATCH"),
            Quote(platform="pdd", day=yesterday, updated_at=f"{yesterday}T12:00:00+08:00",
                  price=200.0, minimum=200.0, mainstream=200.0, low_cluster=200.0,
                  fx_suan=4.5, count=1, signal="WATCH"),
            Quote(platform="xianyu", day=today, updated_at=f"{today}T09:00:00+08:00",
                  price=195.0, minimum=195.0, mainstream=195.0, low_cluster=195.0,
                  fx_suan=4.5, count=1, signal="WATCH"),
        ],
        xianyu_keyword="MG 自由2.0",
        pdd_keyword="MG 自由2.0",
        samples=[
            PublicSample(
                id=1, platform="pdd", capture_date=yesterday,
                captured_at=f"{yesterday}T12:00:00+08:00", source_method="edge_playwright",
                title="万代 MG 自由高达 2.0", price_cny=200.0,
                item_url="https://mobile.yangkeduo.com/goods.html?goods_id=999",
                status="valid", filter_reason="有效报价",
            ),
            # Legacy valid xianyu sample whose condition_tag was stripped before upload.
            PublicSample(
                id=2, platform="xianyu", capture_date=today,
                captured_at=f"{today}T09:00:00+08:00", source_method="edge_playwright",
                title="万代 MG 自由高达 2.0", price_cny=195.0,
                item_url="https://www.goofish.com/item?id=888",
                status="valid", filter_reason="有效报价",
            ),
        ],
    )
    assert cloud.put("/api/publication", headers=auth, json=[model.model_dump(mode="json")]).status_code == 200
    before = cloud.get("/api/kits?q=mg-freedom-2-0").json()[0]
    assert before["pdd_links"] == []
    assert before["pdd"]["mainstream_price_cny"] == 200.0

    # Merge today's PDD rows that are all filtered (0 valid).
    import os
    from pathlib import Path
    cloud_db = Path(os.environ["GUNPLA_CLOUD_DB"])
    with transaction(cloud_db) as cdb:
        res = fleet.Result(
            slug=slug, day=today,
            rows=[{"title": "无关商品", "price_cny": 100.0, "item_url": ""}],
        )
        valid = cloud_pricing.merge(cdb, "pdd", res)
        assert valid == 0

    after = cloud.get("/api/kits?q=mg-freedom-2-0").json()[0]
    # PDD keeps yesterday's valid price instead of being masked by today's empty snapshot.
    assert after["pdd"]["mainstream_price_cny"] == 200.0
    assert after["pdd"]["snapshot_date"] == yesterday.isoformat()
    # Xianyu keeps today's valid price because legacy valid sample retains condition_tag.
    assert after["xianyu"]["mainstream_price_cny"] == 195.0
    assert after["xianyu"]["snapshot_date"] == today.isoformat()
    assert after["price_cny"] == 195.0
    assert after["pdd_links"] == []
    assert cloud.get("/api/overview").json()["priced_kits"] == 1

    market_item = next(m for m in cloud.get("/api/market").json()["models"] if m["slug"] == slug)
    assert market_item["latest"]["pdd"]["price"] == 200.0
    assert market_item["latest"]["xianyu"]["price"] == 195.0

    # Day is still recorded in quotes so missing_today treats today as attempted.
    history = cloud.get(f"/api/history?slug={slug}").json()
    assert any(q["platform"] == "pdd" and q["day"] == today.isoformat() and q["count"] == 0 for q in history)
