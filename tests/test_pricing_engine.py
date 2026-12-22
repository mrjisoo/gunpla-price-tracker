import httpx
import pytest

from app.services import fx_service as fx
from app.services import pricing_engine as engine
from app.services.catalog_service import (
    match_kit_by_query,
    seed_catalog_if_needed,
    update_kit,
)
from app.services.fx_service import set_manual_override
from app.services.settings_service import update_settings


def quote(key, *prices, platform="xianyu"):
    return engine.ingest_listings(
        key, platform, [{"title": "测试", "price_cny": p} for p in prices]
    )


def test_cluster(kit, db):
    result = quote(kit, 200, 201, 210, 270)
    assert result["min_price_cny"] == 200 and result["low_cluster_avg_cny"] == 200.5
    assert result["top3_avg_cny"] == 203.67 and result["median_price_cny"] == 205.5
    assert [r[0] for r in db.execute("SELECT in_low_cluster FROM raw_listings ORDER BY id")] == [
        1,
        1,
        0,
        0,
    ]
    assert quote(kit, 202, 203, 204, 205)["low_cluster_avg_cny"] == 202


def test_signal(kit):
    assert engine.suan(500, 10000) == 5.00
    set_manual_override(4)
    update_settings({"default_metric": "low_cluster"})
    assert quote(kit, 200)["buy_signal"] == "HIGH"
    assert quote(kit, 180)["buy_signal"] == "WATCH"
    assert quote(kit, 160)["buy_signal"] == "BUY_NOW"
    update_settings({"buy_threshold_mode": "custom", "global_target_suan": 3})
    assert quote(kit, 161)["buy_signal"] == "HIGH"
    update_kit(kit, {"target_suan": 4})
    update_settings({"default_metric": "min"})
    assert quote(kit, 162)["buy_signal"] == "BUY_NOW"


@pytest.mark.parametrize("word", ["定金", "空盒", "大班", "素组", "补件", "ＤＡＢＡＮ"])
def test_blacklist(kit, db, word):
    result = engine.ingest_listings(
        kit, "xianyu", [{"price_cny": 200, "condition_tag": word}], skip_title_match=True
    )
    assert result["buy_signal"] == "NO_DATA"
    assert "命中黑名单" in db.execute("SELECT filter_reason FROM raw_listings").fetchone()[0]


def test_cross_kit(db):
    seed_catalog_if_needed()
    for query, titles in [
        ("MG 自由2.0", ["MG 强袭自由 2.0", "RG 自由2.0", "自由1.0", "MGSD 自由2.0"]),
        ("RG 牛高达", ["RG 海牛高达", "RG Hi-Nu Gundam"]),
        ("RG 独角兽高达", ["RG 独角兽报丧女妖", "独角兽菲尼克斯"]),
    ]:
        key = match_kit_by_query(query)["id"]
        result = engine.ingest_listings(
            key,
            "pdd",
            [{"price_cny": 200, "title": t} for t in titles + [query]],
            source_method="extension",
            skip_title_match=True,
        )
        assert result["filtered_count"] == len(titles) and result["valid_count"] == 1


def test_bounds_and_manual(kit, db):
    update_settings({"bait_guard_enabled": False})
    assert quote(kit, None, -2, 0, 99, 100, 480, 481)["valid_count"] == 2
    update_kit(kit, {"edition_type": "pb_limited"})
    assert quote(kit, 100, 1000, 1001)["valid_count"] == 4
    update_kit(kit, {"min_valid_suan": 3, "max_valid_suan": 4})
    assert quote(kit, 120, 160)["valid_count"] == 2
    assert db.execute("SELECT count(*) FROM raw_listings").fetchone()[0] == 12


def test_bait_duplicates_and_pool(kit, db):
    result = quote(kit, 120, 200, 201, 205, 200)
    assert result["valid_count"] == 3 and result["filtered_count"] == 2
    assert (
        db.execute("SELECT status FROM raw_listings WHERE price_cny=120").fetchone()[0]
        == "suspicious_low"
    )
    assert (
        db.execute("SELECT filter_reason FROM raw_listings ORDER BY id DESC").fetchone()[0]
        == "同日重复商品去重"
    )
    pooled = quote(kit, 200, 220, platform="pdd")["snapshots"]["all"]
    assert pooled["valid_count"] == 5 and pooled["low_cluster_avg_cny"] == 201.5
    engine.reaggregate_kit(kit)
    engine.reaggregate_all()
    assert db.execute("SELECT count(*) FROM daily_price_snapshots").fetchone()[0] == 3
    assert quote(kit, 121)["min_price_cny"] == 120


def test_xianyu_requires_sealed_and_rejects_100_cny_accessory(kit, db):
    result = engine.ingest_listings(
        kit,
        "xianyu",
        [
            {"title": "测试 拼装模型 100元包邮", "price_cny": 100, "item_url": "https://www.goofish.com/item?id=1"},
            {"title": "万代 测试 全新未拆 180", "price_cny": 180, "item_url": "https://www.goofish.com/item?id=2"},
            {"title": "万代 测试 全新未拼 185", "price_cny": 185, "item_url": "https://www.goofish.com/item?id=3"},
        ],
        source_method="edge_playwright",
    )
    assert result["valid_count"] == 2 and result["min_price_cny"] == 180
    from app.services.catalog_service import get_kit
    item = get_kit(kit)
    assert [l["price_cny"] for l in item["xianyu_links"]] == [180, 185]
    assert item["xianyu_links"][0]["item_url"] == "https://www.goofish.com/item?id=2"


def test_wtb_and_non_sale_posts(kit, db):
    wtb_titles = [
        "收 测试 全新未拼",
        "180左右收一台 测试",
        "诚心求购 测试 全新",
        "高价回收 万代 测试",
        "测试 全新仅展示不卖",
        "测试 只换不卖 置换海牛",
        "【急收】测试 一盒",
        "收个 测试 全新",
    ]
    valid_titles = [
        "万代 测试 个人收藏全新未拼",
        "全新未拆 万代 测试 板件说明书齐全 带原包装盒 不出盒控 不出到手刀",
    ]
    result = engine.ingest_listings(
        kit,
        "xianyu",
        [{"title": t, "price_cny": 185} for t in wtb_titles + valid_titles],
        source_method="edge_playwright",
    )
    assert result["filtered_count"] == len(wtb_titles)
    assert result["valid_count"] == len(valid_titles)
    reasons = [
        r[0]
        for r in db.execute(
            "SELECT filter_reason FROM raw_listings WHERE status='filtered'"
        ).fetchall()
    ]
    assert len(reasons) == len(wtb_titles)
    assert all("求购/收货/展示贴" in reason for reason in reasons)
    limited = engine.ingest_listings(
        kit,
        "xianyu",
        [{"title": "万代 基地限定 测试 彩色透明 全新未拼", "price_cny": 222}],
        source_method="edge_playwright",
    )
    assert limited["valid_count"] == len(valid_titles)
    assert limited["filtered_count"] == len(wtb_titles) + 1


@pytest.mark.parametrize(
    "failures,source", [(0, "open_er_api"), (1, "frankfurter"), (2, "fallback")]
)
def test_fx_chain(monkeypatch, failures, source):
    urls = []

    def fetch(url, **kwargs):
        urls.append(url)
        if len(urls) <= failures:
            raise httpx.ConnectError("offline")
        return httpx.Response(
            200, request=httpx.Request("GET", url), json={"rates": {"CNY": 0.045236}}
        )

    monkeypatch.setattr(httpx, "get", fetch)
    result = fx.refresh_rate()
    assert result["source"] == source
    assert result["suan_rate"] == (4.6 if failures == 2 else 4.524)
    assert urls == list(fx.ENDPOINTS.values())[: failures + 1]
    failures = 10
    assert fx.refresh_rate() == result
    assert fx.get_history() == [result]
    fx.set_manual_override(4)
    fx.set_manual_override(4.1)
    assert fx.set_manual_override() == result


def test_fx_manual(monkeypatch):
    monkeypatch.setattr(httpx, "get", lambda *a, **k: pytest.fail("unexpected fetch"))
    assert fx.set_manual_override(4)["jpy_to_cny"] == 0.04
    assert fx.refresh_rate()["source"] == "manual"
    assert fx.set_manual_override(jpy_to_cny=0.0452)["suan_rate"] == 4.52
    assert fx.set_manual_override()["source"] == "fallback"
