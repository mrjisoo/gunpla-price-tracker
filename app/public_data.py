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
    price: float | None = Field(gt=0)
    minimum: float | None = Field(gt=0)
    count: int = Field(ge=0)
    signal: Literal["BUY_NOW", "WATCH", "HIGH", "NO_DATA"]
    mainstream: float | None = None
    low_cluster: float | None = None
    fx_suan: float | None = None


class PublicSample(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    id: int
    platform: Literal["xianyu", "pdd"]
    capture_date: date
    captured_at: datetime
    source_method: str
    title: str
    price_cny: float
    seller_name: str = ""
    item_url: str = ""
    condition_tag: str = ""
    status: str
    filter_reason: str = ""
    in_low_cluster: bool = False
    confidence: int | None = None
    evidence: str = ""


class PublicFX(BaseModel):
    rate_date: date
    suan_rate: float
    source: str
    fetched_at: str


class SampleDeletion(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    slug: str = Field(min_length=1, max_length=256)
    platform: Literal["xianyu", "pdd"]
    capture_date: date
    title: str = ""
    price_cny: float
    seller_name: str = ""
    item_url: str = ""


class ModelPrice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slug: str = Field(min_length=1, max_length=256)
    grade: str
    edition_type: Literal["regular", "pb_limited"] = "regular"
    code: str
    name_zh: str
    name_en: str
    series: str
    msrp_jpy: int
    metric: Literal["mainstream", "low_cluster", "min"]
    quotes: list[Quote]
    fx: PublicFX | None = None
    target_suan: float | None = None
    default_target: float | None = None
    xianyu_keyword: str = ""
    pdd_keyword: str = ""
    samples: list[PublicSample] = Field(default_factory=list)

    def digest(self):
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()
