from datetime import date
from fastapi.testclient import TestClient
from app.cloud import create_cloud
from app.services import catalog_service, pricing_engine
from app.services.sync_service import _select
from app.publisher import catalog


def test_pb_seed_and_collection_scope(db):
    assert catalog_service.seed_catalog_if_needed() == 669
    regular = catalog_service.list_kits(edition_type="regular")
    pb = catalog_service.list_kits(edition_type="pb_limited")
    assert (len(regular), len(pb)) == (326, 343)
    assert len(_select("pb_limited", "all", [])) == 343
    kit = next(k for k in pb if k["slug"] == "mg-tallgeese-fluegel")
    assert catalog_service.get_kit(kit["id"])["edition_type"] == "pb_limited"
    assert "多鲁基斯" in catalog_service.search_term(kit, "xianyu")
    assert pricing_engine.title_error(kit, "MG 多鲁基斯 普通版", "MG 多鲁基斯 普通版")
    stats = pricing_engine.ingest_listings(
        kit["id"], "xianyu",
        [dict(title=kit["name_zh"]+" 全新未拼",price_cny=kit["msrp_jpy"]*.15)],
        "edge_playwright",
    )
    assert stats["batch_stats"]["valid"] == 1
    assert catalog()[kit["slug"]].edition_type == "pb_limited"


def test_cloud_pb_legacy_worker_compatibility(tmp_path, monkeypatch):
    monkeypatch.setenv("GUNPLA_CLOUD_DB", str(tmp_path/"cloud.db"))
    monkeypatch.setenv("GUNPLA_SYNC_TOKEN", "x"*48)
    with TestClient(create_cloud()) as web:
        rows = web.get("/api/kits?edition_type=pb_limited").json()
        assert len(rows) == 343
        assert web.get("/api/overview").json()["total_kits"] == 669
        kit = next(k for k in rows if k["slug"]=="mg-tallgeese-fluegel")
        assert kit["edition_type"]=="pb_limited"
        assert kit["price_cny"] is None
        web.headers["Authorization"]="Bearer "+"x"*48
        legacy = dict(node="old",name="old",primary=False,capacity={"xianyu":1})
        updated = dict(node="new",name="new",primary=False,capacity={"xianyu":1,"pb_limited":1})
        web.post("/api/fleet/beat",json=legacy).raise_for_status()
        plan = {"targets":{"xianyu":[kit["slug"]]}}
        assert web.post("/api/fleet/start",json=plan).status_code == 409
        web.post("/api/fleet/beat",json=updated).raise_for_status()
        web.post("/api/fleet/start",json=plan).raise_for_status()
        assert web.post("/api/fleet/beat",json=legacy).json()["assignments"] == []
        work=web.post("/api/fleet/beat",json=updated).json()["assignments"][0]
        row=dict(title=kit["name_zh"]+" 全新未拼",price_cny=kit["msrp_jpy"]*.15)
        report=dict(lease=work["lease"],state="completed",
                    results=[dict(slug=kit["slug"],day=date.today().isoformat(),rows=[row])])
        result=web.post("/api/fleet/beat",json=dict(updated,reports=[report])).json()
        assert result["done"]==1 and result["groups"][0]["valid"]==1
        saved=web.get(f"/api/kits/{kit['id']}").json()
        assert saved["edition_type"]=="pb_limited" and saved["price_cny"]==row["price_cny"]
        item=dict(slug=kit["slug"],platform="xianyu",capture_date=date.today().isoformat(),**row)
        assert web.post("/api/publication/delete-samples",json=[item]).json()=={"deleted":1}
        assert web.get(f"/api/kits/{kit['id']}").json()["price_cny"] is None
