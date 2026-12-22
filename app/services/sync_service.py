import asyncio
import json
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import date
from uuid import uuid4

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from ..collectors import edge_playwright as edge, pdd_ddk, third_party_api
from ..db import now, transaction
from . import catalog_service, fx_service, pricing_engine, settings_service


def _job(row) -> dict:
    job = dict(row)
    job["scope"] = json.loads(job.pop("scope_json"))
    return job


def get_job(job_id: str) -> dict:
    with transaction(write=False) as db:
        row = db.execute("SELECT * FROM sync_jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            raise KeyError(job_id)
        return _job(row)


def list_jobs(limit: int = 30) -> list[dict]:
    with transaction(write=False) as db:
        return [_job(row) for row in db.execute(
            "SELECT * FROM sync_jobs ORDER BY rowid DESC LIMIT ?", (limit,)
        )]


def create_job(job_type: str, scope: dict, total_items: int = 0) -> dict:
    key = str(uuid4())
    with transaction() as db:
        db.execute("""INSERT INTO sync_jobs(id,job_type,status,scope_json,total_items,started_at)
                      VALUES (?,?,'pending',?,?,?)""",
                   (key, job_type, json.dumps(scope), total_items, now()))
    return get_job(key)


def update_job(job_id: str, **changes) -> dict:
    if changes.get("status") in ("completed", "failed", "cancelled"):
        changes["finished_at"] = now()
    fields = ("status", "message", "processed_items", "current_platform",
              "current_kit_id", "current_kit_name", "finished_at", "total_items")
    selected = [k for k in fields if k in changes]
    if not selected or changes.keys() - set(fields):
        raise ValueError("无效任务字段")
    with transaction() as db:
        db.execute("UPDATE sync_jobs SET " + ",".join(k+"=?" for k in selected) + " WHERE id=?",
                   (*[changes[k] for k in selected], job_id))
    return get_job(job_id)


def _select(scope: str, grade: str, kit_ids: list[int], platforms: list[str] | None = None) -> list[dict]:
    kits = catalog_service.list_kits(
        grade=grade or "all", watchlist_only=scope == "watchlist", sort="code_asc",
        priced_only=scope == "priced",
    )
    if scope == "unpriced":
        targets = platforms or ["xianyu"]
        return [k for k in kits if any(k.get(p) is None for p in targets)]
    if scope == "missing_today":
        today = date.today().isoformat()
        targets = platforms or ["xianyu"]
        with transaction(write=False) as db:
            captured = {
                (r[0], r[1])
                for r in db.execute(
                    "SELECT DISTINCT kit_id, platform FROM raw_listings WHERE capture_date=?",
                    (today,),
                )
            }
        return [k for k in kits if any((k["id"], p) not in captured for p in targets)]
    if scope == "kit_ids":
        by_id = {k["id"]: k for k in kits}
        if not kit_ids:
            raise ValueError("请选择模型")
        return [by_id[key] for key in dict.fromkeys(kit_ids)]
    return kits


def get_extension_queue(scope: str = "watchlist", grade: str = "all", limit: int = 30) -> list[dict]:
    today = date.today().isoformat()
    kits = _select(scope, grade, [])
    for kit in kits:
        kit["last_snapshot_date"] = (kit["all"] or {}).get("snapshot_date")
    kits.sort(key=lambda k: (not k["is_watchlist"], k["last_snapshot_date"] == today,
                             k["last_snapshot_date"] or ""))
    fields = ("id", "code", "grade", "name_zh", "msrp_jpy", "xianyu_url", "pdd_url",
              "last_snapshot_date")
    return [{k: kit[k] for k in fields} for kit in kits[:limit]]


@dataclass
class Active:
    mode: str
    uses_edge: bool = False
    resume: asyncio.Event = field(default_factory=asyncio.Event)
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None


class SyncManager:
    def __init__(self) -> None:
        self.active: dict[str, Active] = {}
        self.scheduler: AsyncIOScheduler | None = None

    def start(self) -> None:
        with transaction() as db:
            db.execute("""UPDATE sync_jobs SET status='cancelled', finished_at=?, message='服务重启'
                          WHERE status IN ('pending','running','waiting_human')""", (now(),))
        self.scheduler = AsyncIOScheduler(timezone="Asia/Shanghai")
        self.reschedule(settings_service.get_settings()["schedule_time"])
        self.scheduler.start()

    def reschedule(self, schedule_time: str) -> None:
        hour, minute = map(int, schedule_time.split(":"))
        if self.scheduler:
            self.scheduler.add_job(self.daily, "cron", hour=hour, minute=minute,
                                   id="daily", replace_existing=True)

    async def daily(self) -> None:
        self.trigger_sync("daily_all")

    async def stop(self) -> None:
        if self.scheduler:
            self.scheduler.shutdown(wait=False)
            self.scheduler = None
        tasks = [a.task for a in self.active.values() if a.task]
        for key in list(self.active):
            self.cancel_job(key)
        await asyncio.gather(*tasks, return_exceptions=True)

    def _check_edge(self) -> None:
        if any(a.uses_edge for a in self.active.values()):
            raise ValueError("已有 Edge 任务运行中")

    async def open_login_wizard(self, platform: str = "xianyu") -> dict:
        stale = [
            (k, a) for k, a in list(self.active.items())
            if a.uses_edge and a.mode != "edge_login" and get_job(k)["status"] == "waiting_human"
        ]
        for k, a in stale:
            self.cancel_job(k)
            if a.task:
                await asyncio.gather(a.task, return_exceptions=True)
        self._check_edge()
        label = {"xianyu": "闲鱼", "pdd": "拼多多（手机版）", "both": "闲鱼和拼多多"}[platform]
        total = 2 if platform == "both" else 1
        key = create_job("edge_login", {"platform": platform}, total)["id"]
        job = update_job(key, status="waiting_human", message=(
            f"已在弹出的 Edge 窗口中打开{label}，请完成登录（只需一次，自动记住登录态）；"
            "登录完成后点击「我已完成登录」"))
        active = self.active[key] = Active("edge_login", uses_edge=True)
        active.task = asyncio.create_task(self._login(key, active, platform, total, label))
        active.task.add_done_callback(lambda _: self.active.pop(key, None))
        return job

    async def _login(self, key: str, active: Active, platform: str = "xianyu", total: int = 1, label: str = "闲鱼") -> None:
        try:
            await edge.open_login_session(active.resume, active.cancel, platform)
            if active.cancel.is_set():
                raise asyncio.CancelledError
            with transaction() as db:
                db.execute("INSERT OR REPLACE INTO app_settings VALUES ('_edge_profile_ready','true',?)",
                           (now(),))
            update_job(key, status="completed", processed_items=total,
                       message=f"已完成{label}登录态绑定，现在可以一键自动抓取报价")
        except asyncio.CancelledError:
            update_job(key, status="cancelled", message="已取消")
        except Exception as exc:
            update_job(key, status="failed", message=str(exc)[:500])

    def trigger_sync(self, mode: str, scope: str = "watchlist", grade: str = "all",
                     kit_ids: list[int] | None = None, platforms: list[str] | None = None) -> dict:
        settings = settings_service.get_settings()
        configured = pdd_ddk.is_configured(settings)
        if mode == "pdd_ddk" and not configured:
            raise ValueError("请先配置多多进宝")
        routes = {}
        for platform in platforms or pricing_engine.PLATFORMS:
            if mode == "edge_playwright":
                routes[platform] = mode
            elif mode in ("auto", "daily_all"):
                if third_party_api.is_configured(settings):
                    routes[platform] = "third_party_api"
                elif platform == "pdd" and configured:
                    routes[platform] = "pdd_ddk"
                elif mode == "auto" or settings["daily_edge_enabled"]:
                    routes[platform] = "edge_playwright"
        if mode == "pdd_ddk":
            routes = {"pdd": mode}
        kits = _select(scope, grade, kit_ids or [], list(routes)) if routes else []
        plan = [(kit, platform, source) for kit in kits for platform, source in routes.items()
                if mode != "daily_all" or source != "edge_playwright"
                or scope == "watchlist" or kit["is_watchlist"]]
        # Complete unattended requests before a browser verification can pause the job.
        plan.sort(key=lambda item: item[2] == "edge_playwright")
        uses_edge = any(source == "edge_playwright" for _, _, source in plan)
        if uses_edge:
            self._check_edge()
        if not plan and mode not in ("daily_all", "fx_only"):
            if scope == "watchlist":
                raise ValueError("关注清单为空，请先给想追踪的模型点亮 ☆，或改选「暂无报价 / 今日未抓价 / 抓当前页闲鱼 / 按比例」")
            raise ValueError("没有符合条件的模型")
        meta = dict(scope=scope, grade=grade, kit_ids=kit_ids or [], platforms=list(routes))
        job = create_job("daily_schedule" if mode == "daily_all" else mode, meta,
                         len(plan) + int(mode in ("fx_only", "daily_all")))
        key = job["id"]
        active = self.active[key] = Active(mode, uses_edge)
        active.task = asyncio.create_task(self._run(key, active, plan, settings))
        active.task.add_done_callback(lambda _: self.active.pop(key, None))
        return job

    async def _run(self, key: str, active: Active, plan: list, settings: dict) -> None:
        done = count = 0
        errors: dict[str, str] = {}
        mode = active.mode
        try:
            update_job(key, status="running")
            if mode in ("fx_only", "daily_all"):
                rate = await asyncio.to_thread(fx_service.refresh_rate)
                done += 1
                update_job(key, processed_items=done, message=f"汇率 {rate['suan_rate']} 算")
            async with AsyncExitStack() as stack:
                if any(source != "edge_playwright" for _, _, source in plan):
                    client = await stack.enter_async_context(httpx.AsyncClient(timeout=15))
                edge_started = False
                edge_failures = 0
                for kit, platform, source in plan:
                    if source in errors:
                        continue
                    update_job(key, current_kit_id=kit["id"], current_kit_name=kit["name_zh"],
                               current_platform=platform, message="采集中")
                    try:
                        if source == "edge_playwright":
                            if edge_started:
                                await edge.delay()
                            else:
                                page = await stack.enter_async_context(edge.browser())
                                edge_started = True
                            rows = await edge.collect(
                                page, kit[platform+"_url"],
                                lambda msg: update_job(key, status="waiting_human", message=msg),
                                active.resume, active.cancel,
                            )
                            edge_failures = 0
                        elif source == "third_party_api":
                            rows = await third_party_api.fetch_kit_listings(kit, platform, settings, client)
                        else:
                            rows = await pdd_ddk.fetch_kit_listings(kit, settings, client)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        if source == "edge_playwright":
                            edge_failures += 1
                            if edge_failures < 3 and "closed" not in str(exc).lower():
                                done += 1
                                update_job(key, processed_items=done, message=f"单页超时已跳过：{kit['name_zh']}")
                                continue
                        # Stop requests to this provider, keep independent routes and daily rebuild.
                        errors[source] = str(exc)[:500]
                        continue
                    if active.cancel.is_set():
                        raise asyncio.CancelledError
                    if rows:
                        await asyncio.to_thread(
                            pricing_engine.ingest_listings, kit["id"], platform, rows, source
                        )
                        if source == "edge_playwright":
                            with transaction() as db:
                                db.execute(
                                    "INSERT OR REPLACE INTO app_settings VALUES ('_edge_profile_ready','true',?)",
                                    (now(),),
                                )
                    count += len(rows)
                    done += 1
                    update_job(key, processed_items=done)
            if mode == "daily_all":
                await asyncio.to_thread(pricing_engine.reaggregate_all)
            summary = f"采集 {count} 条报价"
            if mode in ("daily_all", "fx_only"):
                summary = f"汇率 {rate['suan_rate']} 算 ({rate['source']})，" + summary
            if errors:
                update_job(key, status="failed", message=summary + "，" + "，".join(errors.values()))
            else:
                update_job(key, status="completed", message=summary)
        except asyncio.CancelledError:
            update_job(key, status="cancelled", message="已取消")
        except Exception as exc:
            update_job(key, status="failed", message=str(exc)[:500])

    def resume_job(self, job_id: str) -> dict:
        if get_job(job_id)["status"] != "waiting_human" or job_id not in self.active:
            raise ValueError("任务未等待人工处理")
        self.active[job_id].resume.set()
        return update_job(job_id, status="running", message="继续采集")

    def trigger_auto_on_open(self, platform: str = "xianyu") -> dict:
        settings = settings_service.get_settings()
        if not settings.get("auto_sync_on_open", True):
            return {"triggered": False, "reason": "disabled"}
        if any(a.uses_edge for a in self.active.values()):
            return {"triggered": False, "reason": "active_job"}
        today = date.today().isoformat()
        with transaction(write=False) as db:
            ready = db.execute(
                "SELECT 1 FROM app_settings WHERE key='_edge_profile_ready' AND value_json='true'"
            ).fetchone()
            skipped = db.execute(
                "SELECT value_json FROM app_settings WHERE key='_auto_open_skipped_date'"
            ).fetchone()
        if skipped and json.loads(skipped[0]) == today:
            return {"triggered": False, "reason": "skipped_today"}
        has_api = third_party_api.is_configured(settings) or (
            platform == "pdd" and pdd_ddk.is_configured(settings)
        )
        if not ready and not has_api:
            return {"triggered": False, "reason": "not_bound"}
        kits = _select("watchlist", "all", [])
        if not kits:
            return {"triggered": False, "reason": "empty_watchlist"}
        missing = [
            k["id"]
            for k in kits
            if (k.get(platform) or {}).get("snapshot_date") != today
        ]
        if not missing:
            return {"triggered": False, "reason": "up_to_date"}
        job = self.trigger_sync(
            mode="auto", scope="kit_ids", kit_ids=missing, platforms=[platform]
        )
        return {"triggered": True, "reason": "started", "count": len(missing), "job": job}

    def cancel_job(self, job_id: str) -> dict:
        job = get_job(job_id)
        active = self.active.get(job_id)
        if not active or job["finished_at"]:
            return job
        active.cancel.set()
        if active.task:
            active.task.cancel()
        if active.mode == "auto":
            with transaction() as db:
                db.execute(
                    "INSERT OR REPLACE INTO app_settings VALUES ('_auto_open_skipped_date',?,?)",
                    (json.dumps(date.today().isoformat()), now()),
                )
        return update_job(job_id, status="cancelled", message="已取消")


manager = SyncManager()
