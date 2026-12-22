import asyncio
import json
import time
from collections import deque
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import date
from uuid import uuid4

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from ..collectors import edge_playwright as edge, goofish_monitor as goofish, pdd_ddk, third_party_api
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
            "SELECT * FROM sync_jobs ORDER BY (finished_at IS NULL) DESC, rowid DESC LIMIT ?", (limit,)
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
              "current_kit_id", "current_kit_name", "finished_at", "total_items", "scope_json")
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
                    "SELECT DISTINCT kit_id, platform FROM raw_listings WHERE capture_date=? AND trim(title) NOT IN ('消息','到第')",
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
    platform: str = ""
    accounts: tuple = ()
    gate: asyncio.Event = field(default_factory=asyncio.Event)
    confirms: dict = field(default_factory=dict)
    workers: dict = field(default_factory=dict)
    scope: dict = field(default_factory=dict)

    def __post_init__(self):
        self.gate.set()


class SyncManager:
    def __init__(self) -> None:
        self.active: dict[str, Active] = {}
        self.next_pdd = {}
        self.scheduler: AsyncIOScheduler | None = None

    def start(self) -> None:
        with transaction() as db:
            db.execute("""UPDATE sync_jobs SET status='cancelled', finished_at=?, message='服务重启'
                          WHERE status IN ('pending','running','waiting_human','paused')""", (now(),))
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

    def cooldown(self, account=None):
        key = f"_pdd_until_{account}" if account else "_pdd_until"
        with transaction(write=False) as db:
            row = db.execute("SELECT value_json FROM app_settings WHERE key=?", (key,)).fetchone()
        return float(row[0]) if row else 0

    def hold(self, a, seconds, account=None):
        until = max(time.time()+seconds, self.cooldown(account))
        key = f"_pdd_until_{account}" if account else "_pdd_until"
        with transaction() as db:
            db.execute("INSERT OR REPLACE INTO app_settings VALUES (?,?,?)",(key,str(until),now()))
        if account is None:
            a.scope["until"] = until
            a.gate.clear()
        return until

    async def dispatch(self, a, account):
        while True:
            await a.gate.wait()
            if not a.uses_edge or a.platform != "pdd":
                return
            delay = self.next_pdd.get(account,0) - time.monotonic()
            if delay <= 0:
                self.next_pdd[account] = time.monotonic()+30
                return
            await asyncio.sleep(delay)

    def busy(self, platform):
        return any(a.platform == platform and a.mode != "edge_login" for a in self.active.values())

    def accounts(self):
        with transaction(write=False) as db:
            flags = dict(db.execute("SELECT key,value_json FROM app_settings WHERE key GLOB '_acct_*'"))
        return {p: dict(second=flags.get(f"_acct_{p}_second") == "true",
                        ready=flags.get(f"_acct_{p}_ready") == "true",
                        busy=self.busy(p),
                        states={n: goofish.login_state_summary(edge.ROOT, p, n) for n in (1, 2)})
                for p in pricing_engine.PLATFORMS}

    def import_login_state(self, platform: str, account: int, content: str) -> dict:
        if platform not in pricing_engine.PLATFORMS or account not in (1, 2):
            raise ValueError("平台或账号无效")
        self._check_accounts(platform, [account])
        snapshot = goofish.parse_login_state_payload(content, platform)
        summary = goofish.save_login_state_dict(edge.ROOT, platform, account, snapshot)
        with transaction() as db:
            flag = f"_acct_{platform}_ready" if account == 2 else f"_acct_{platform}_main"
            db.execute("INSERT OR REPLACE INTO app_settings VALUES (?,'true',?)", (flag, now()))
            if account == 1:
                db.execute("INSERT OR REPLACE INTO app_settings VALUES ('_edge_profile_ready','true',?)", (now(),))
        return summary

    def delete_login_state(self, platform: str, account: int) -> dict:
        if platform not in pricing_engine.PLATFORMS or account not in (1, 2):
            raise ValueError("平台或账号无效")
        self._check_accounts(platform, [account])
        path = goofish.state_file_path(edge.ROOT, platform, account)
        if path.is_file():
            path.unlink()
        return goofish.login_state_summary(edge.ROOT, platform, account)

    def configure(self, platform, second):
        if second and not self.accounts()[platform]["ready"]:
            raise ValueError("请先登录账号 2 并确认")
        with transaction() as db:
            db.execute("INSERT OR REPLACE INTO app_settings VALUES (?,?,?)",
                       (f"_acct_{platform}_second", json.dumps(second), now()))
        return self.accounts()

    def _launch(self, job, active, coro):
        key = job["id"]
        self.active[key] = active
        active.task = asyncio.create_task(coro)
        active.task.add_done_callback(lambda _: self.active.pop(key, None))
        return job

    def _check_accounts(self, platform, accounts):
        if any(a.platform == platform and set(accounts).intersection(a.accounts)
               for a in self.active.values()):
            raise ValueError("该账号正在使用中，请先完成登录或采集")

    async def open_login_wizard(self, platform="xianyu", account=1):
        targets = pricing_engine.PLATFORMS if platform == "both" else [platform]
        for p in targets:
            self._check_accounts(p, [account])
        jobs = []
        for p in targets:
            active = Active("edge_login", True, platform=p, accounts=(account,))
            job = create_job("edge_login", {"platform":p, "account":account}, 1)
            key = job["id"]
            job = update_job(key, status="waiting_human", current_platform=p,
                             message=f"请在 Chrome 中登录账号 {account}，完成后确认")
            jobs.append(self._launch(job, active, self._login(key, active, account)))
        return jobs[0]

    async def _login(self, key, active, account):
        try:
            await edge.open_login_session(active.resume, active.cancel, active.platform, account)
            if not active.resume.is_set() or active.cancel.is_set():
                raise asyncio.CancelledError
            with transaction() as db:
                flag = f"_acct_{active.platform}_ready" if account == 2 else f"_acct_{active.platform}_main"
                db.execute("INSERT OR REPLACE INTO app_settings VALUES (?,'true',?)", (flag, now()))
                if account == 1:
                    db.execute("INSERT OR REPLACE INTO app_settings VALUES ('_edge_profile_ready','true',?)",(now(),))
            update_job(key, status="completed", processed_items=1, message=f"账号 {account} 已确认登录")
        except asyncio.CancelledError:
            update_job(key, status="cancelled", message="已取消")
        except Exception as exc:
            update_job(key, status="failed", message=str(exc)[:250])

    def trigger_sync(self, mode, scope="watchlist", grade="all", kit_ids=None, platforms=None, start_paused=False):
        settings = settings_service.get_settings()
        config = self.accounts()
        plans, skipped = [], []
        selected = list(dict.fromkeys(pricing_engine.PLATFORMS if platforms is None else platforms))
        if mode == "pdd_ddk":
            if not pdd_ddk.is_configured(settings):
                raise ValueError("请先配置多多进宝")
            selected = ["pdd"]
        for p in selected:
            if mode == "fx_only":
                break
            if mode == "pdd_ddk":
                source = mode
            elif mode != "edge_playwright" and third_party_api.is_configured(settings):
                source = "third_party_api"
            elif mode != "edge_playwright" and p == "pdd" and pdd_ddk.is_configured(settings):
                source = "pdd_ddk"
            elif mode != "daily_all" or settings["daily_edge_enabled"]:
                source = "edge_playwright"
            else:
                continue
            browser = source == "edge_playwright"
            accounts = (1,2) if browser and config[p]["second"] else (1,)
            try:
                if self.busy(p):
                    raise ValueError("已有任务运行中")
                if browser:
                    self._check_accounts(p, accounts)
                kits = _select(scope, grade, kit_ids or [], [p])
                if mode == "daily_all" and browser:
                    kits = [k for k in kits if k["is_watchlist"]]
                if not kits:
                    raise ValueError("关注清单为空" if scope=="watchlist" else "没有符合条件的模型")
                plans.append((p,source,accounts[:len(kits)],kits))
            except ValueError as exc:
                skipped.append(("闲鱼" if p=="xianyu" else "拼多多")+"："+str(exc))
        jobs = []
        batch = str(uuid4())
        for p, source, accounts, kits in plans:
            info = dict(scope=scope, grade=grade, kit_ids=kit_ids or [], platforms=[p],
                        batch=batch, source=source)
            a = Active(mode, source=="edge_playwright", platform=p,
                       accounts=accounts if source=="edge_playwright" else (), scope=info)
            if start_paused:
                a.gate.clear()
            if browser and p=="pdd" and self.cooldown()>time.time():
                a.scope["until"]=self.cooldown()
                a.gate.clear()
            job = create_job("daily_schedule" if mode=="daily_all" else mode, info, len(kits))
            jobs.append(self._launch(job,a,self._run(job["id"],a,source,accounts,kits,settings)))
        if mode in ("daily_all","fx_only"):
            job = create_job("daily_schedule" if mode=="daily_all" else mode, {"platforms":[],"batch":batch},1)
            jobs.append(self._launch(job,Active(mode),self._fx(job["id"], mode)))
        if not jobs:
            raise ValueError("；".join(skipped) or "请选择平台")
        return jobs[0] | {"job_ids":[j["id"] for j in jobs], "skipped":skipped}

    async def _fx(self, key, mode):
        try:
            update_job(key,status="running")
            rate = await asyncio.to_thread(fx_service.refresh_rate)
            if mode == "daily_all":
                await asyncio.to_thread(pricing_engine.reaggregate_all)
            update_job(key,status="completed",processed_items=1,message=f"汇率 {rate['suan_rate']} 算")
        except asyncio.CancelledError:
            update_job(key,status="cancelled",message="已取消")
        except Exception as exc:
            update_job(key,status="failed",message=str(exc)[:250])

    def _report(self, key, a, final=None):
        workers = list(a.workers.values())
        total = sum(w["done"] for w in workers)
        count = sum(w["quotes"] for w in workers)
        errors = sum(w["errors"] for w in workers)
        current = next((w for w in workers if w["kit"]), {})
        live = [w for w in workers if w["state"] not in ("done","failed")]
        state = final or ("paused" if not a.gate.is_set() else
                          "waiting_human" if live and all(w["state"] in ("verify","cooling") for w in live) else "running")
        valid = sum(w["valid"] for w in workers)
        filtered = sum(w["filtered"] for w in workers)
        info = a.scope | dict(workers=workers, searched=total, quotes=count, valid=valid, filtered=filtered, errors=errors)
        message = f"已搜索 {total} · 原始报价 {count} · 有效报价 {valid} · 过滤数量 {filtered}" + (f" · {errors} 次异常" if errors else "")
        if final=="failed":
            message += " · " + next((w["error"] for w in workers if w.get("error")), "部分模型未完成")
        if state=="paused":
            message += " · 已停止派发"
            if a.scope.get("until"):
                message += " · 拼多多繁忙，请稍后手动继续"
        return update_job(key, status=state, processed_items=total, current_platform=a.platform,
                          current_kit_id=current.get("kit"),current_kit_name=current.get("name",""),
                          scope_json=json.dumps(info,ensure_ascii=False),message=message)

    async def _run(self, key, a, source, accounts, kits, settings):
        queue = deque(kits)
        for n in accounts:
            a.workers[n] = dict(account=n, state="starting", kit=None, name="", done=0, quotes=0, valid=0, filtered=0, errors=0)
            a.confirms[n] = asyncio.Event()
        self._report(key,a)

        async def worker(n):
            empty_streak = 0
            retry = None
            w = a.workers[n]
            async def cool(until,reason):
                a.confirms[n].clear()
                w.update(state="cooling",until=until,prompt=reason)
                self._report(key,a)
                await a.confirms[n].wait()
                w.pop("until",None)
                w.update(state="idle")
                await a.gate.wait()

            def verify(msg):
                w.update(state="verify", prompt=msg)
                self._report(key,a)
            try:
                await a.gate.wait()
                if a.uses_edge and a.platform=="pdd" and self.cooldown(n)>time.time():
                    await cool(self.cooldown(n),"账号处于冷却期")
                async with AsyncExitStack() as stack:
                    if a.uses_edge:
                        page = await stack.enter_async_context(edge.browser(a.platform,n))
                    else:
                        client = await stack.enter_async_context(httpx.AsyncClient(timeout=15))
                    failures = 0
                    while queue or retry is not None:
                        if a.uses_edge and w["done"]:
                            await edge.delay()
                        await self.dispatch(a,n)
                        if (not queue and retry is None) or a.cancel.is_set():
                            break
                        kit = retry if retry is not None else queue.popleft()
                        retry = None
                        w.update(state="running", kit=kit["id"], name=kit["name_zh"])
                        self._report(key,a)
                        try:
                            if a.uses_edge:
                                rows = await edge.collect(page,kit[a.platform+"_url"],verify,a.confirms[n],a.cancel)
                            else:
                                provider = pdd_ddk if source=="pdd_ddk" else third_party_api
                                rows = await provider.fetch_kit_listings(kit,a.platform,settings,client)
                            if a.uses_edge and a.platform=="pdd":
                                empty_streak = 0 if rows else empty_streak+1
                                if empty_streak>=3:
                                    empty_streak = 0
                                    retry = kit
                                    await cool(self.hold(a,600,n),"连续三次无结果，请检查搜索页")
                                    continue
                        except edge.PlatformBusy as exc:
                            retry = kit
                            empty_streak = 0
                            if exc.platform_wide:
                                self.hold(a,exc.seconds)
                                w.update(state="idle")
                                self._report(key,a)
                            else:
                                await cool(self.hold(a,exc.seconds,n),"业务繁忙")
                            continue
                        except Exception as exc:
                            failures += 1
                            if failures >= 3 or not a.uses_edge or "closed" in str(exc).lower():
                                raise
                            w.update(errors=w["errors"]+1,error=str(exc)[:140])
                            rows = []
                        else:
                            failures = 0
                        if a.cancel.is_set():
                            raise asyncio.CancelledError
                        stats = dict(raw=0, valid=0, filtered=0)
                        if rows:
                            # Commit one result atomically before advancing the platform counter.
                            stats = pricing_engine.ingest_listings(kit["id"],a.platform,rows,source)["batch_stats"]
                            if a.uses_edge and n==1 and not w.get("bound"):
                                with transaction() as db:
                                    db.execute("INSERT OR REPLACE INTO app_settings VALUES ('_edge_profile_ready','true',?)",(now(),))
                                w["bound"]=True
                        w.update(done=w["done"]+1,quotes=w["quotes"]+stats["raw"],
                                 valid=w["valid"]+stats["valid"],filtered=w["filtered"]+stats["filtered"],kit=None,name="",state="idle")
                        self._report(key,a)
                w["state"]="done"
            except asyncio.CancelledError:
                if a.cancel.is_set():
                    raise
                w.update(state="failed",errors=w["errors"]+1,error="浏览器已关闭")
            except Exception as exc:
                w.update(state="failed",errors=w["errors"]+1,error=str(exc)[:160])
            finally:
                if not a.cancel.is_set():
                    self._report(key,a)

        try:
            async with asyncio.TaskGroup() as group:
                for n in accounts:
                    group.create_task(worker(n))
            failed = queue or any(w["errors"] for w in a.workers.values())
            self._report(key,a,"failed" if failed else "completed")
        except asyncio.CancelledError:
            self._report(key,a,"cancelled")
        except Exception as exc:
            update_job(key,status="failed",message=str(exc)[:250])

    def pause_job(self, job_id):
        a = self.active.get(job_id)
        if not a or not a.workers or a.cancel.is_set() or get_job(job_id)["finished_at"]:
            raise ValueError("没有可暂停的采集任务")
        a.gate.clear()
        return self._report(job_id,a)

    def resume_job(self, job_id, account=None):
        a = self.active.get(job_id)
        if not a or a.cancel.is_set() or get_job(job_id)["finished_at"]:
            raise ValueError("任务已结束")
        if a.mode=="edge_login":
            a.resume.set()
            return update_job(job_id,status="running",message="正在保存登录状态")
        if not a.gate.is_set() and account is None:
            remaining = a.scope.get("until",0)-time.time()
            if remaining>0:
                raise ValueError(f"平台冷却中，请在 {int(remaining)+1} 秒后再试")
            a.scope.pop("until",None)
            a.gate.set()
        else:
            pending=[n for n,w in a.workers.items() if w["state"] in ("verify","cooling")]
            if account is None and len(pending)==1:
                account=pending[0]
            if account not in pending:
                raise ValueError("请选择待验证的账号")
            if a.workers[account].get("until",0)>time.time():
                raise ValueError("该账号仍在冷却，请稍后继续")
            a.workers[account]["state"]="running"
            a.confirms[account].set()
        return self._report(job_id,a)

    def trigger_auto_on_open(self, platform: str = "xianyu") -> dict:
        settings = settings_service.get_settings()
        if not settings.get("auto_sync_on_open", True):
            return {"triggered": False, "reason": "disabled"}
        if self.busy(platform):
            return {"triggered": False, "reason": "active_job"}
        today = date.today().isoformat()
        with transaction(write=False) as db:
            ready = db.execute(
                "SELECT 1 FROM app_settings WHERE key='_edge_profile_ready' AND value_json='true'"
            ).fetchone()
            skipped = db.execute(
                "SELECT value_json FROM app_settings WHERE key=?", ("_skip_" + platform,)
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
        if active.task and not active.task.cancelling():
            active.task.cancel()
        if active.mode == "auto":
            with transaction() as db:
                db.execute(
                    "INSERT OR REPLACE INTO app_settings VALUES (?,?,?)",
                    ("_skip_" + active.platform, json.dumps(date.today().isoformat()), now()),
                )
        return update_job(job_id, status="cancelled", message="已取消")


manager = SyncManager()
