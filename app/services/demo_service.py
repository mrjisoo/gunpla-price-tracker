"""Opt-in synthetic samples. No network or automatic seeding."""

from datetime import date, timedelta
from math import sin
from random import Random
from sqlite3 import Connection

from ..db import find_kit, transaction, unpack_kit
from .pricing_engine import PLATFORMS, aggregate_day, append_rows
from .settings_service import read_settings

FEATURED = {
    "RG-01",
    "RG-05",
    "RG-14",
    "RG-25",
    "RG-29",
    "RG-32",
    "RG-36",
    "RG-40",
    "rg-tallgeese-iii",
    "rg-sword-impulse",
    "mg-freedom-2-0",
    "mg-justice",
    "mg-gundam-barbatos",
    "mg-nu-ka",
    "mg-hi-nu-ka",
    "mg-sazabi-ka",
    "mg-zeta-ka",
    "mgex-strike-freedom",
    "mg-tallgeese-fluegel",
    "mg-gundam-f90",
    "pg-unicorn",
    "pg-strike-freedom",
    "pgu-rx-78-2",
    "pg-unicorn-gundam-perfectibility",
    "pg-gundam-exia",
}


def _clear(db: Connection, settings: dict) -> int:
    days = db.execute(
        "SELECT DISTINCT kit_id,capture_date FROM raw_listings WHERE source_method='demo' AND kit_id IN (SELECT id FROM kits WHERE edition_type IN ('regular','pb_limited'))"
    ).fetchall()
    removed = db.execute("DELETE FROM raw_listings WHERE source_method='demo' AND kit_id IN (SELECT id FROM kits WHERE edition_type IN ('regular','pb_limited'))").rowcount
    for key, day in days:
        aggregate_day(db, find_kit(db, key), day, settings)
    return removed


def clear_demo_data() -> int:
    with transaction() as db:
        return _clear(db, read_settings(db))


def load_demo_data() -> int:
    rng = Random(8787)
    today = date.today()
    with transaction() as db:
        settings = read_settings(db)
        _clear(db, settings)
        kits = [
            unpack_kit(r)
            for r in db.execute("SELECT * FROM kits WHERE edition_type IN ('regular','pb_limited') ORDER BY id")
            if r["slug"] in FEATURED or r["code"] in FEATURED
        ]
        for kit in kits:
            base = (
                rng.uniform(3.6, 5.5) if kit["edition_type"] == "regular" else rng.uniform(5.5, 8)
            )
            for age in range(30):
                day = (today - timedelta(days=age)).isoformat()
                trend = base + 0.3 * sin(age / 5 + kit["id"])
                for platform in PLATFORMS:
                    price = kit["msrp_jpy"] * (trend + rng.uniform(-0.15, 0.3)) / 100
                    title = kit["name_zh"] + " 全新未拼"
                    rows = [
                        {
                            "title": title,
                            "seller_name": f"演示店铺{i}",
                            "price_cny": round(price * f, 2),
                        }
                        for i, f in enumerate((1, 1.015, 1.03, 1.09, 1.26))
                    ]
                    rows.extend(
                        [
                            {"title": title + " 定金", "price_cny": 20},
                            {
                                "title": title + " " + rng.choice(["空盒", "素组", "大班", "补件"]),
                                "price_cny": round(price * 0.35),
                            },
                            {
                                "title": title,
                                "seller_name": "演示特价",
                                "price_cny": round(price * 0.65, 2),
                            },
                        ]
                    )
                    append_rows(db, kit["id"], platform, rows, "demo", day)
                aggregate_day(db, kit, day, settings)
        return len(kits)
