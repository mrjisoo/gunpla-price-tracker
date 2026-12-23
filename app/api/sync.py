from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import Field

from ..schemas import Model, Platform
from ..services.sync_service import get_extension_queue, list_jobs, manager

router = APIRouter(prefix="/api/sync")
Grade = Literal["all", "MG", "RG", "PG"]


class Trigger(Model):
    mode: Literal["fx_only", "pdd_ddk", "edge_playwright", "daily_all", "auto"]
    scope: Literal["all", "watchlist", "grade", "kit_ids", "priced", "unpriced", "missing_today", "regular", "pb_limited"] = "watchlist"
    grade: Grade = "all"
    kit_ids: list[int] = []
    start_paused: bool = False
    platforms: list[Platform] = ["xianyu", "pdd"]


@router.get("/jobs")
def jobs(limit: int = Query(30, ge=1, le=500)) -> list[dict]:
    return list_jobs(limit)


@router.post("/open-login")
async def open_login(platform: Literal["xianyu", "pdd", "both"] = "xianyu", account: int = Query(1, ge=1)) -> dict:
    try:
        return await manager.open_login_wizard(platform, account)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/auto-on-open")
async def auto_on_open(platform: Platform = "xianyu") -> dict:
    if manager.fleet and manager.fleet.distributed:
        if manager.fleet.pub.mode=="worker":
            return {"triggered":False,"reason":"worker"}
        plan=manager.trigger_auto_on_open(platform,plan_only=True)
        if "missing" not in plan:
            return plan
        try:
            await manager.fleet.dispatch("missing_today","all",plan["missing"],[platform])
        except ValueError:
            return {"triggered":False,"reason":"busy"}
        return {"triggered":True,"count":len(plan["missing"]),"fleet":True}
    return manager.trigger_auto_on_open(platform)


@router.post("/trigger")
async def trigger(data: Trigger) -> dict:
    if data.scope == "grade" and data.grade == "all":
        raise ValueError("请选择系列")
    try:
        if manager.fleet and manager.fleet.distributed and data.mode!="fx_only":
            if data.mode=="daily_all":
                manager.trigger_sync("fx_only")
            state=await manager.fleet.dispatch(data.scope,data.grade,data.kit_ids,data.platforms)
            return {"fleet":True,"run":state["run"]}
        return manager.trigger_sync(**data.model_dump())
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/jobs/{job_id}/resume")
async def resume(job_id: str, account: int | None = Query(None, ge=1)) -> dict:
    return manager.resume_job(job_id, account)


@router.post("/jobs/{job_id}/pause")
async def pause(job_id: str) -> dict:
    return manager.pause_job(job_id)


class LoginStatePayload(Model):
    platform: Platform = "xianyu"
    account: int = Field(1, ge=1)
    content: str = Field(min_length=2)


@router.post("/login-state")
async def import_login_state(data: LoginStatePayload) -> dict:
    try:
        return manager.import_login_state(data.platform, data.account, data.content)
    except ValueError as exc:
        msg = str(exc)
        status = 409 if "正在使用中" in msg else 422
        raise HTTPException(status, msg) from exc


@router.delete("/login-state")
async def delete_login_state(
    platform: Platform = "xianyu", account: int = Query(1, ge=1)
) -> dict:
    try:
        return manager.delete_login_state(platform, account)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


class AccountPoolAction(Model):
    platform: Platform = "xianyu"
    action: Literal["add", "toggle", "remove", "clear_blacklist"]
    account: int | None = Field(None, ge=1)
    enabled: bool | None = None


@router.post("/account-pool")
async def account_pool(data: AccountPoolAction) -> dict:
    try:
        if data.action == "add":
            return manager.add_account(data.platform)
        if data.action == "toggle":
            if data.account is None or data.enabled is None:
                raise ValueError("请指定账号和启用状态")
            return manager.toggle_account(data.platform, data.account, data.enabled)
        if data.action == "remove":
            if data.account is None:
                raise ValueError("请指定要移除的账号")
            return manager.remove_account(data.platform, data.account)
        return manager.clear_blacklist(data.platform, data.account)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/accounts")
def accounts() -> dict:
    return manager.accounts()


@router.post("/accounts/{platform}")
async def configure(platform: Platform, second: bool) -> dict:
    return manager.configure(platform, second)


@router.post("/jobs/{job_id}/cancel")
async def cancel(job_id: str) -> dict:
    return manager.cancel_job(job_id)


@router.get("/extension-queue")
def queue(scope: Literal["all", "watchlist", "grade", "priced", "unpriced", "missing_today", "regular", "pb_limited"] = "watchlist",
          grade: Grade = "all", limit: int = Query(30, ge=1, le=1000)) -> list[dict]:
    return get_extension_queue(scope, grade, limit)
