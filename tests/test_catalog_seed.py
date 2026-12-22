import json
import re
from collections import Counter
from datetime import date, timedelta

from app.db import SEED_PATH, init_db
from app.schemas import Kit
from app.services import catalog_service as catalog
from app.services.demo_service import clear_demo_data, load_demo_data
from app.services.pricing_engine import ingest_listings, reject, title_error


def test_schema(db):
    init_db()
    assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert {
        r[0]
        for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    } == {"kits", "app_settings", "sync_jobs", "daily_price_snapshots", "raw_listings", "fx_rates"}


def test_seed(db):
    data = json.loads(SEED_PATH.read_text("utf8"))
    assert len(data) == len({k["slug"] for k in data}) == len({k["code"] for k in data}) >= 850
    grades = Counter(k["grade"] for k in data)
    assert grades["RG"] >= 150 and grades["MG"] >= 600 and grades["PG"] >= 60
    assert {k["edition_type"] for k in data} == {
        "regular", "pb_limited", "gundam_base", "event_limited"
    }
    counts = Counter((k["grade"], k["edition_type"]) for k in data)
    for grade, regular, limited in [("RG", 43, 15), ("MG", 135, 25), ("PG", 18, 8)]:
        assert counts[grade, "regular"] >= regular
        assert counts[grade, "pb_limited"] + counts[grade, "gundam_base"] >= limited
    assert {f"RG-{n:02}" for n in range(1, 44)} <= {k["code"] for k in data}
    for k in data:
        Kit.model_validate(k)
        assert k["name_zh"].startswith(k["grade"])
        assert not re.search(
            r"evangelion|\beva\b|gaogaigar|godzilla|patlabor|macross|ingram|dunbine|"
            r"armored core|kamen rider|ultraman|dragon ball|b-club|\bled\b|action base",
            k["name_en"] + " " + k["series"], re.I,
        )
        assert k["msrp_jpy"] > 0 and k["match_tokens"] and k["exclude_tokens"]
        for field in ("name_zh", "name_en", "search_keyword_xianyu", "search_keyword_pdd"):
            assert not title_error(k, k[field], k[field]), k
    assert catalog.seed_catalog_if_needed() == len(data)
    assert not catalog.list_kits(priced_only=True)
    for query, conflict in [
        ("MG 自由2.0", "强袭自由"),
        ("RG 牛高达", "海牛"),
        ("RG 海牛高达", "福冈"),
        ("RG 独角兽高达", "报丧"),
        ("RG 沙扎比", "福冈"),
    ]:
        assert conflict in catalog.match_kit_by_query(query)["exclude_tokens"]
    assert catalog.match_kit_by_query("独角兽") is None
    catalog.update_kit(1, {"msrp_jpy": 3333})
    assert catalog.seed_catalog_if_needed() == 0
    assert catalog.get_kit(1)["msrp_jpy"] == 3333


def test_edition_price_limits_and_finish_guards():
    data = json.loads(SEED_PATH.read_text("utf8"))
    regular = next(k for k in data if k["slug"] == "mg-freedom-2-0")
    for suffix in ("彩透", "透明", "电镀", "钛合金", "环保", "循环色", "PB限定"):
        title = f"MG 自由2.0 {suffix}"
        assert title_error(regular, title, title)
    row = dict(title="", condition_tag="", source_method="manual", batch_id="verified:test")
    for edition in ("regular", "pb_limited", "gundam_base", "event_limited"):
        kit = Kit.model_validate(regular | {"edition_type": edition, "msrp_jpy": 10000}).model_dump()
        low, high = (250, 1200) if edition == "regular" else (250, 2500)
        for price in (low - 1, low, high, high + 1):
            reason = reject(row | {"price_cny": price}, kit, {"blacklist_keywords": []})
            assert bool(reason) == (price < low or price > high)


def test_upgrade_preserves_user_data_and_stars(db):
    data = json.loads(SEED_PATH.read_text("utf8"))
    first = catalog.create_kit(data[0] | {"msrp_jpy": 1234, "notes": "保留", "is_watchlist": True})
    second = catalog.create_kit(data[1] | {"target_suan": 3.9})
    assert catalog.seed_catalog_if_needed() == len(data) - 2
    assert db.execute("SELECT count(*) FROM kits").fetchone()[0] == len(data)
    assert db.execute("SELECT count(*) FROM kits WHERE is_watchlist=1").fetchone()[0] == 1
    for original in (first, second):
        saved = catalog.get_kit(original["id"])
        assert all(saved[key] == original[key] for key in Kit.model_fields)
    catalog.update_kit(first["id"], {"is_watchlist": False})
    assert catalog.seed_catalog_if_needed() == 0
    assert not catalog.list_kits(watchlist_only=True)


def test_seed_never_auto_stars_watchlist(db):
    catalog.seed_catalog_if_needed()
    assert not catalog.list_kits(watchlist_only=True)
    assert catalog.seed_catalog_if_needed() == 0
    assert not catalog.list_kits(watchlist_only=True)


def test_seed_names_do_not_match_other_kits():
    data = json.loads(SEED_PATH.read_text("utf8"))
    for kit in data:
        for other in data:
            if kit is not other:
                for field in ("name_zh", "name_en"):
                    assert title_error(kit, other[field], other[field]), (
                        kit["slug"],
                        other["slug"],
                    )


def test_crud_and_board(db, kit):
    for offset, price in [(7, 180), (0, 160)]:
        ingest_listings(
            kit,
            "pdd",
            [{"title": "测试", "price_cny": price}],
            capture_date=date.today() - timedelta(days=offset),
        )
    catalog.update_kit(kit, {"is_watchlist": True, "notes": "'; DROP TABLE kits;"})
    (row,) = catalog.list_kits(
        q="测试",
        grade="MG",
        platform="pdd",
        metric="min",
        buy_only=True,
        watchlist_only=True,
        priced_only=True,
        sort="drop_7d_desc",
    )
    assert row["price_delta_7d"] == -20 and row["sparkline"] == [None] * 6 + [160]
    assert row["suan"] == 4 and row["suan_delta"] == -0.6
    assert row["pdd_url"].endswith(f"#gunpla_kit_id={kit}") and row["xianyu"] is None
    catalog.update_kit(kit, {"msrp_jpy": 3200})
    assert catalog.get_kit(kit)["suan"] == 5
    assert catalog.delete_kit(kit) and catalog.get_kit(kit) is None
    for query in ("SELECT * FROM raw_listings", "SELECT * FROM daily_price_snapshots"):
        assert not db.execute(query).fetchall()


def test_demo_roundtrip(db):
    catalog.seed_catalog_if_needed()
    key = catalog.match_kit_by_query("RG-01")["id"]
    ingest_listings(key, "pdd", [{"price_cny": 128}], skip_title_match=True)
    assert load_demo_data() == 25
    assert db.execute("SELECT count(*) FROM daily_price_snapshots").fetchone()[0] == 2250
    assert (
        db.execute("SELECT count(*) FROM raw_listings WHERE status='suspicious_low'").fetchone()[0]
        > 0
    )
    assert clear_demo_data() == 12000
    assert db.execute("SELECT count(*) FROM raw_listings").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM daily_price_snapshots").fetchone()[0] == 2
    assert catalog.get_kit(key)["price_cny"] == 128
