import json
from datetime import date
from sqlite3 import Connection

from ..db import now, transaction
from ..schemas import Settings


def read_settings(db: Connection) -> dict:
    values = {
        key: json.loads(value)
        for key, value in db.execute(
            r"SELECT key, value_json FROM app_settings WHERE key NOT LIKE '\_%' ESCAPE '\'"
        )
    }
    return Settings.model_validate(values).model_dump()


def get_settings() -> dict:
    with transaction(write=False) as db:
        return read_settings(db)


def save_settings(db: Connection, changes: dict) -> dict:
    values = Settings.model_validate(read_settings(db) | changes).model_dump()
    if "manual_fx_rate" in changes and values["manual_fx_rate"] is None:
        day = date.today().isoformat()
        db.execute("DELETE FROM fx_rates WHERE rate_date=? AND source='manual'", (day,))
        saved = db.execute("SELECT value_json FROM app_settings WHERE key='_live_rate'").fetchone()
        if saved:
            rate = json.loads(saved[0])
            if rate["rate_date"] == day:
                db.execute(
                    """INSERT OR IGNORE INTO fx_rates VALUES
                              (:rate_date,:jpy_to_cny,:suan_rate,:source,:fetched_at)""",
                    rate,
                )
            db.execute("DELETE FROM app_settings WHERE key='_live_rate'")
    db.executemany(
        """
        INSERT INTO app_settings VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at
    """,
        [(k, json.dumps(values[k], ensure_ascii=False), now()) for k in changes],
    )
    return values


def update_settings(changes: dict) -> dict:
    with transaction() as db:
        return save_settings(db, changes)
