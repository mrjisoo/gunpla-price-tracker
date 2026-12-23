from fastapi import APIRouter
from pydantic import PositiveFloat

from ..collectors import pdd_ddk, third_party_api
from ..db import ROOT, transaction
from ..schemas import Model
from ..services import catalog_service, demo_service, fx_service, pricing_engine, settings_service
from ..services.sync_service import list_jobs, manager

router = APIRouter(prefix="/api")
SECRETS = ("pdd_client_secret", "third_party_api_secret")


class FxOverride(Model):
    suan_rate: PositiveFloat | None = None
    jpy_to_cny: PositiveFloat | None = None
    clear: bool = False


@router.get("/fx/latest")
def fx_latest() -> dict:
    return fx_service.get_latest_rate() | {"history": fx_service.get_history()}


@router.post("/fx/refresh")
def fx_refresh() -> dict:
    return fx_service.refresh_rate()


@router.post("/fx/override")
def fx_override(data: FxOverride) -> dict:
    if sum([data.clear, data.suan_rate is not None, data.jpy_to_cny is not None]) != 1:
        raise ValueError("请选择一种汇率或清除覆盖")
    return fx_service.set_manual_override(data.suan_rate, jpy_to_cny=data.jpy_to_cny)


@router.get("/overview")
def overview() -> dict:
    kits = catalog_service.list_kits()
    deals = [k for k in kits if k["buy_signal"] == "BUY_NOW"]
    jobs = list_jobs(1)
    with transaction(write=False) as db:
        config = settings_service.read_settings(db)
        has_demo = db.execute("SELECT 1 FROM raw_listings WHERE source_method='demo' LIMIT 1").fetchone() is not None
        ready = db.execute(
            "SELECT 1 FROM app_settings WHERE key='_edge_profile_ready' AND value_json='true'"
        ).fetchone()
    return dict(fx=fx_service.get_latest_rate(), total_kits=len(kits), has_demo=has_demo,
                extension_path=str((ROOT / "extension").resolve()),
                configured_sources=dict(
                    edge_profile_ready=bool(ready),
                    pdd_ddk=pdd_ddk.is_configured(config),
                    third_party_api=third_party_api.is_configured(config)),
                watchlist_count=sum(k["is_watchlist"] for k in kits),
                grade_counts={g: sum(k["grade"] == g for k in kits) for g in ("RG", "MG", "PG")},
                edition_counts={e: sum(k["edition_type"] == e for k in kits) for e in ("regular", "pb_limited")},
                priced_kits=sum(k["price_cny"] is not None for k in kits),
                buy_now_count=len(deals), watchlist_buy_now_count=sum(k["is_watchlist"] for k in deals),
                last_sync_job=jobs[0] if jobs else None)


def masked(settings: dict) -> dict:
    result = settings.copy()
    for key in SECRETS:
        result[key + "_configured"] = bool(settings[key].strip())
        result[key] = ""
    return result


@router.get("/settings")
def settings() -> dict:
    return masked(settings_service.get_settings())


@router.put("/settings")
async def update(changes: dict) -> dict:
    for key in SECRETS:
        changes.pop(key + "_configured", None)
        if changes.pop("clear_" + key, False) is True:
            changes[key] = ""
        elif not str(changes.get(key) or "").strip():
            changes.pop(key, None)
    saved = settings_service.update_settings(changes)
    if "schedule_time" in changes:
        manager.reschedule(saved["schedule_time"])
    return masked(saved)


@router.post("/settings/reaggregate-all")
def rebuild() -> dict:
    pricing_engine.reaggregate_all()
    return {"ok": True}


@router.post("/demo/load")
def load() -> dict:
    return {"kits": demo_service.load_demo_data()}


@router.post("/demo/clear")
def clear() -> dict:
    return {"removed": demo_service.clear_demo_data()}
