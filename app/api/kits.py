from datetime import date as Date
from typing import Literal

from fastapi import APIRouter, Request

from ..db import find_kit, transaction
from ..publisher import record_sample_deletion
from ..services.settings_service import read_settings
from ..schemas import Kit
from ..services import catalog_service as catalog, pricing_engine

router = APIRouter(prefix="/api/kits")
Platform = Literal["all", "xianyu", "pdd"]


@router.get("")
def kits(
    grade: str = "all", edition_type: str = "all", platform: Platform = "all",
    metric: Literal["min", "low_cluster", "mainstream"] | None = None, buy_only: bool = False,
    watchlist_only: bool = False, priced_only: bool = False, q: str = "",
    sort: Literal["suan_asc", "suan_delta_asc", "price_asc", "drop_7d_desc",
                  "msrp_desc", "code_asc"] = "suan_asc",
) -> list[dict]:
    return catalog.list_kits(grade, edition_type, platform, metric, buy_only,
                             watchlist_only, priced_only, q, sort)


@router.post("")
def create(data: Kit) -> dict:
    return catalog.create_kit(data)


@router.get("/{kit_id}")
def detail(kit_id: int) -> dict:
    kit = catalog.get_kit(kit_id)
    if not kit:
        raise KeyError(kit_id)
    return kit


@router.patch("/{kit_id}")
def patch(kit_id: int, changes: dict) -> dict:
    return catalog.update_kit(kit_id, changes)


@router.delete("/{kit_id}")
def delete(kit_id: int) -> dict:
    if not catalog.delete_kit(kit_id):
        raise KeyError(kit_id)
    return {"deleted": True}


@router.get("/{kit_id}/trend")
def trend(kit_id: int, days: int | Literal["all"] = 30) -> dict:
    if days == "all":
        days = 0
    if not 0 <= days <= 36500:
        raise ValueError("天数超出范围")
    return catalog.get_kit_trend(kit_id, days)


@router.get("/{kit_id}/samples")
def samples(kit_id: int, date: Date | None = None, platform: Platform = "all") -> dict:
    return catalog.get_kit_samples(kit_id, date.isoformat() if date else None, platform)


@router.post("/{kit_id}/reaggregate")
def rebuild(kit_id: int) -> dict:
    pricing_engine.reaggregate_kit(kit_id)
    return detail(kit_id)

@router.delete("/{kit_id}/samples/{sample_id}")
async def delete_sample(kit_id: int, sample_id: int, request: Request) -> dict:
    publisher = getattr(request.app.state, "publisher", None)
    queued = False
    with transaction() as db:
        kit = find_kit(db, kit_id)
        row = db.execute(
            """SELECT capture_date, platform, title, price_cny, seller_name, item_url
               FROM raw_listings WHERE kit_id=? AND id=?""",
            (kit_id, sample_id),
        ).fetchone()
        if row is None:
            raise KeyError(sample_id)
        db.execute("DELETE FROM raw_listings WHERE kit_id=? AND id=?", (kit_id, sample_id))
        pricing_engine.aggregate_day(db, kit, row["capture_date"], read_settings(db))
        if publisher and publisher.enabled and row["platform"] in ("xianyu", "pdd"):
            record_sample_deletion(
                db,
                slug=kit["slug"],
                platform=row["platform"],
                capture_date=row["capture_date"],
                title=row["title"],
                price_cny=row["price_cny"],
                seller_name=row["seller_name"] or "",
                item_url=row["item_url"] or "",
            )
            queued = True
    cloud_synced = await publisher.flush_deletions() if queued else False
    return {"deleted": True, "cloud_synced": cloud_synced}
