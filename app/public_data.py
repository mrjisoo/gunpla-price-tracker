"""Allowlist of fields that may leave the collector."""
import hashlib
import os
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


def sync_token():
    value = os.getenv("GUNPLA_SYNC_TOKEN", "")
    if len(value) < 32 or not value.isascii() or not value.isprintable() or " " in value:
        raise RuntimeError("请配置至少 32 位的随机 GUNPLA_SYNC_TOKEN")
    return value


class Quote(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    platform: Literal["all", "xianyu", "pdd"]
    day: date
    updated_at: datetime
    price: float = Field(gt=0)
    minimum: float = Field(gt=0)
    count: int = Field(gt=0)
    signal: Literal["BUY_NOW", "WATCH", "HIGH", "NO_DATA"]


class ModelPrice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slug: str = Field(min_length=1, max_length=256)
    grade: str
    code: str
    name_zh: str
    name_en: str
    series: str
    msrp_jpy: int
    metric: Literal["mainstream", "low_cluster", "min"]
    quotes: list[Quote] = Field(max_length=90)

    def digest(self):
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()
