import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEED_PATH = ROOT / "app/data/catalog_seed.json"
HOST = "127.0.0.1"
PORT = 8787
KIT_TOKEN_FIELDS = ("match_tokens", "exclude_tokens")


def db_path() -> Path:
    return Path(os.getenv("GUNPLA_DB_PATH") or ROOT / "data/gunpla.db")


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def unpack_kit(row: sqlite3.Row) -> dict:
    result = dict(row)
    for key in KIT_TOKEN_FIELDS:
        result[key] = json.loads(result.pop(key + "_json"))
    result["is_watchlist"] = bool(result["is_watchlist"])
    return result


def find_kit(db: sqlite3.Connection, kit_id: int) -> dict:
    row = db.execute("SELECT * FROM kits WHERE edition_type IN ('regular','pb_limited') AND id=?", (kit_id,)).fetchone()
    if row is None:
        raise KeyError(kit_id)
    return unpack_kit(row)


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    file = Path(path or db_path())
    file.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(file, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA journal_mode=WAL")
    return db


@contextmanager
def transaction(
    path: str | Path | None = None, *, write: bool = True
) -> Iterator[sqlite3.Connection]:
    with closing(connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


def init_db(path: str | Path | None = None) -> None:
    with closing(connect(path)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS sync_checks(
            job TEXT, kit INTEGER, terms TEXT, PRIMARY KEY(job,kit))""")
        if db.execute("PRAGMA user_version").fetchone()[0] < 1:
            db.executescript(SCHEMA)
        if db.execute("PRAGMA user_version").fetchone()[0] < 2:
            cols = {
                row[1]
                for row in db.execute("PRAGMA table_info(daily_price_snapshots)")
            }
            for col in ("mainstream_price_cny", "mainstream_suan"):
                if col not in cols:
                    db.execute(f"ALTER TABLE daily_price_snapshots ADD COLUMN {col} REAL")
            db.execute("PRAGMA user_version=2")


SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS kits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT UNIQUE NOT NULL,
    code TEXT NOT NULL,
    grade TEXT NOT NULL,
    sub_line TEXT NOT NULL DEFAULT '',
    edition_type TEXT NOT NULL DEFAULT 'regular',
    name_zh TEXT NOT NULL,
    name_en TEXT NOT NULL DEFAULT '',
    series TEXT NOT NULL DEFAULT '',
    release_year INTEGER,
    msrp_jpy INTEGER NOT NULL,
    msrp_note TEXT NOT NULL DEFAULT '',
    search_keyword_xianyu TEXT NOT NULL,
    search_keyword_pdd TEXT NOT NULL,
    match_tokens_json TEXT NOT NULL DEFAULT '[]',
    exclude_tokens_json TEXT NOT NULL DEFAULT '[]',
    min_valid_suan REAL,
    max_valid_suan REAL,
    target_suan REAL,
    is_watchlist INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fx_rates (
    rate_date TEXT PRIMARY KEY,
    jpy_to_cny REAL NOT NULL,
    suan_rate REAL NOT NULL,
    source TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS raw_listings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kit_id INTEGER NOT NULL REFERENCES kits(id) ON DELETE CASCADE,
    platform TEXT NOT NULL,
    capture_date TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    source_method TEXT NOT NULL,
    title TEXT NOT NULL,
    price_cny REAL NOT NULL,
    seller_name TEXT NOT NULL DEFAULT '',
    item_url TEXT NOT NULL DEFAULT '',
    condition_tag TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    filter_reason TEXT NOT NULL DEFAULT '',
    in_low_cluster INTEGER NOT NULL DEFAULT 0,
    batch_id TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS daily_price_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kit_id INTEGER NOT NULL REFERENCES kits(id) ON DELETE CASCADE,
    snapshot_date TEXT NOT NULL,
    platform TEXT NOT NULL,
    min_price_cny REAL,
    low_cluster_avg_cny REAL,
    mainstream_price_cny REAL,
    top3_avg_cny REAL,
    median_price_cny REAL,
    valid_count INTEGER NOT NULL DEFAULT 0,
    filtered_count INTEGER NOT NULL DEFAULT 0,
    fx_suan REAL NOT NULL,
    min_suan REAL,
    low_cluster_suan REAL,
    mainstream_suan REAL,
    buy_signal TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (kit_id, snapshot_date, platform)
);
CREATE TABLE IF NOT EXISTS sync_jobs (
    id TEXT PRIMARY KEY,
    job_type TEXT NOT NULL,
    status TEXT NOT NULL,
    scope_json TEXT NOT NULL DEFAULT '{}',
    total_items INTEGER NOT NULL DEFAULT 0,
    processed_items INTEGER NOT NULL DEFAULT 0,
    current_kit_id INTEGER,
    current_kit_name TEXT NOT NULL DEFAULT '',
    current_platform TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS raw_day ON raw_listings(kit_id, capture_date, platform);
PRAGMA user_version=2;
COMMIT;
"""
