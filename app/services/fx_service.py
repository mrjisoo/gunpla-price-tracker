import json
import math
from datetime import date, timedelta
from sqlite3 import Connection

import httpx

from ..db import now, transaction
from .settings_service import read_settings, save_settings

ENDPOINTS = {
    "open_er_api": "https://open.er-api.com/v6/latest/JPY",
    "frankfurter": "https://api.frankfurter.app/latest?from=JPY&to=CNY",
}


def rate_record(rate: float, source: str, day: str) -> dict:
    return {
        "rate_date": day,
        "jpy_to_cny": rate,
        "suan_rate": round(rate * 100, 3),
        "source": source,
        "fetched_at": now(),
    }


def store_rate(db: Connection, record: dict) -> dict:
    # A date has only one FX row. Preserve its live quote across manual edits.
    if record["source"] == "manual":
        previous = db.execute(
            "SELECT * FROM fx_rates WHERE rate_date=? AND source!='manual'", (record["rate_date"],)
        ).fetchone()
        if previous:
            db.execute(
                "INSERT OR REPLACE INTO app_settings VALUES ('_live_rate',?,?)",
                (json.dumps(dict(previous)), now()),
            )
    db.execute(
        """
        INSERT INTO fx_rates VALUES (:rate_date,:jpy_to_cny,:suan_rate,:source,:fetched_at)
        ON CONFLICT(rate_date) DO UPDATE SET jpy_to_cny=excluded.jpy_to_cny,
        suan_rate=excluded.suan_rate, source=excluded.source, fetched_at=excluded.fetched_at
    """,
        record,
    )
    return record


def rate_for(db: Connection, day: str, settings: dict) -> dict:
    if day == date.today().isoformat() and settings["manual_fx_rate"]:
        return rate_record(settings["manual_fx_rate"], "manual", day)
    row = db.execute(
        """
        SELECT * FROM fx_rates WHERE rate_date<=? AND (source!='manual' OR rate_date=?)
        ORDER BY rate_date DESC LIMIT 1
    """,
        (day, day),
    ).fetchone()
    return dict(row) if row else rate_record(0.046, "fallback", day)


def get_latest_rate() -> dict:
    with transaction(write=False) as db:
        return rate_for(db, date.today().isoformat(), read_settings(db))


def refresh_rate() -> dict:
    record = None
    if get_latest_rate()["source"] != "manual":
        for source, url in ENDPOINTS.items():
            try:
                response = httpx.get(url, timeout=5, follow_redirects=True)
                response.raise_for_status()
                rate = float(response.json()["rates"]["CNY"])
                if math.isfinite(rate) and rate > 0:
                    record = rate_record(rate, source, date.today().isoformat())
                    break
            except (httpx.HTTPError, ValueError, TypeError, KeyError, OverflowError):
                continue
    with transaction() as db:
        current = rate_for(db, date.today().isoformat(), read_settings(db))
        if current["source"] == "manual":
            return store_rate(db, current)
        if record:
            return store_rate(db, record)
        return store_rate(db, current) if current["source"] == "fallback" else current


def set_manual_override(suan_rate: float | None = None, *, jpy_to_cny: float | None = None) -> dict:
    rate = jpy_to_cny if suan_rate is None else suan_rate / 100
    day = date.today().isoformat()
    with transaction() as db:
        settings = save_settings(db, {"manual_fx_rate": rate})
        if rate is None:
            return rate_for(db, day, settings)
        return store_rate(db, rate_record(rate, "manual", day))


def get_history(days: int = 30) -> list[dict]:
    today = date.today()
    with transaction(write=False) as db:
        return [
            dict(row)
            for row in db.execute(
                "SELECT * FROM fx_rates WHERE rate_date BETWEEN ? AND ? ORDER BY rate_date",
                ((today - timedelta(days=days - 1)).isoformat(), today.isoformat()),
            )
        ]
