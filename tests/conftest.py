from contextlib import closing

import os

import pytest

# Never upload temporary test data using a developer's .env.
os.environ["GUNPLA_ROLE"] = "collector"
os.environ["GUNPLA_CLOUD_URL"] = ""

from app.db import connect, init_db
from app.services.catalog_service import create_kit


@pytest.fixture(autouse=True)
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("GUNPLA_DB_PATH", str(tmp_path / "tracker.db"))
    init_db()
    with closing(connect()) as connection:
        yield connection


@pytest.fixture
def kit(db):
    return create_kit(
        {
            "slug": "sample",
            "grade": "MG",
            "code": "S",
            "name_zh": "测试",
            "msrp_jpy": 4000,
            "search_keyword_xianyu": "测试",
            "search_keyword_pdd": "测试",
            "match_tokens": ["测试", "sample"],
        }
    )["id"]
