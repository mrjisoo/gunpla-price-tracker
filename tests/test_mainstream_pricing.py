import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from app.db import init_db
from app.main import app
from app.services import pricing_engine as engine


def test_mainstream_price_edge_cases_and_outliers():
    assert engine.mainstream_price([]) is None
    assert engine.mainstream_price([180]) == 180
    assert engine.mainstream_price([180, 200]) == 190
    assert engine.mainstream_price([150, 200, 400]) == 200
    assert engine.mainstream_price([100, 190, 210, 500]) == 200
    # Identical values (IQR == 0)
    assert engine.mainstream_price([200, 200, 200, 200, 200]) == 200
    # Multiple low bait outliers + extreme high spike are excluded by IQR + trim
    prices = [110, 115, 195, 198, 200, 200, 202, 205, 208, 450]
    ms = engine.mainstream_price(prices)
    assert 198 <= ms <= 203, ms


def test_v1_to_v2_schema_migration(tmp_path: Path):
    db_file = tmp_path / "legacy_v1.db"
    con = sqlite3.connect(db_file)
    con.executescript(
        """
        CREATE TABLE daily_price_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kit_id INTEGER NOT NULL,
            snapshot_date TEXT NOT NULL,
            platform TEXT NOT NULL,
            min_price_cny REAL,
            low_cluster_avg_cny REAL,
            top3_avg_cny REAL,
            median_price_cny REAL,
            valid_count INTEGER NOT NULL DEFAULT 0,
            filtered_count INTEGER NOT NULL DEFAULT 0,
            fx_suan REAL NOT NULL,
            min_suan REAL,
            low_cluster_suan REAL,
            buy_signal TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (kit_id, snapshot_date, platform)
        );
        INSERT INTO daily_price_snapshots (
            kit_id, snapshot_date, platform, min_price_cny, low_cluster_avg_cny,
            valid_count, filtered_count, fx_suan, min_suan, low_cluster_suan,
            buy_signal, updated_at
        ) VALUES (1, '2026-12-22', 'xianyu', 180, 182, 3, 1, 4.2, 4.5, 4.55, 'WATCH', '2026-12-22T10:00:00+08:00');
        PRAGMA user_version=1;
        """
    )
    con.commit()
    con.close()

    init_db(db_file)

    con = sqlite3.connect(db_file)
    assert con.execute("PRAGMA user_version").fetchone()[0] == 2
    cols = {r[1] for r in con.execute("PRAGMA table_info(daily_price_snapshots)")}
    assert "mainstream_price_cny" in cols
    assert "mainstream_suan" in cols
    row = con.execute("SELECT kit_id, min_price_cny, mainstream_price_cny FROM daily_price_snapshots").fetchone()
    assert row == (1, 180.0, None)
    con.close()


def test_xianyu_min_and_mainstream_api_and_trend(db, kit, monkeypatch):
    monkeypatch.setenv("GUNPLA_SKIP_STARTUP_FX", "1")
    # Ingest 7 xianyu listings including a low bait and a high outlier.
    # kit msrp_jpy = 4000 (regular bounds: 2.5~12 suan -> 100~480 CNY).
    prices = [160, 165, 198, 200, 200, 202, 380]
    engine.ingest_listings(
        kit,
        "xianyu",
        [{"title": f"测试 #{i}", "price_cny": p} for i, p in enumerate(prices)],
    )
    with TestClient(app) as client:
        assert client.get("/api/settings").json()["default_metric"] == "mainstream"

        default_rows = client.get("/api/kits?priced_only=true").json()
        assert len(default_rows) == 1
        assert default_rows[0]["price_cny"] == 190.75
        assert default_rows[0]["price_cny"] == default_rows[0]["xianyu_mainstream_price_cny"]
        assert default_rows[0]["suan"] == default_rows[0]["xianyu_mainstream_suan"]

        rows = client.get("/api/kits?metric=mainstream&platform=xianyu&priced_only=true").json()
        assert len(rows) == 1
        item = rows[0]
        assert item["xianyu_min_price_cny"] == 160
        assert item["xianyu_min_suan"] == 4.0
        assert item["xianyu_mainstream_price_cny"] == item["price_cny"]
        # 380 is filtered by IQR; trimmed mean of [165, 198, 200, 200] is 190.75.
        assert item["xianyu_mainstream_price_cny"] == 190.75
        assert item["xianyu_mainstream_suan"] == item["suan"]

        detail = client.get(f"/api/kits/{kit}").json()
        assert detail["xianyu"]["min_price_cny"] == 160
        assert detail["xianyu"]["mainstream_price_cny"] == item["xianyu_mainstream_price_cny"]
        assert detail["xianyu_min_price_cny"] == 160
        assert detail["xianyu_mainstream_price_cny"] == item["xianyu_mainstream_price_cny"]

        trend = client.get(f"/api/kits/{kit}/trend?days=7").json()
        assert trend["xianyu"]["min_price"][-1] == 160
        assert trend["xianyu"]["mainstream_price"][-1] == item["xianyu_mainstream_price_cny"]
        assert trend["xianyu"]["mainstream_suan"][-1] == item["xianyu_mainstream_suan"]
