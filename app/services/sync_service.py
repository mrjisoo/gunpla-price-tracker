import asyncio
import random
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
from .rotation_pool import RotationPool, parse_proxy_pool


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
        edition_type=scope if scope in ("regular","pb_limited") else "all",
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
        return [by_id[key] for key in dict.fromkeys(kit_ids) if key in by_id]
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


async def _wait_any(*events: asyncio.Event) -> None:
    tasks = [asyncio.create_task(e.wait()) for e in events]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@dataclass
class Active:
    mode: str
    uses_edge: bool = False
    resume: asyncio.Event = field(default_factory=asyncio.Event)
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    platform: str = ""
    accounts: set = field(default_factory=set)
    gate: asyncio.Event = field(default_factory=asyncio.Event)
    confirms: dict = field(default_factory=dict)
    workers: dict = field(default_factory=dict)
    scope: dict = field(default_factory=dict)
    queue: deque = field(default_factory=deque)
    seen_kits: set = field(default_factory=set)
    stream_open: bool = False
    work_event: asyncio.Event = field(default_factory=asyncio.Event)
    kit_outcomes: dict[int, dict] = field(default_factory=dict)

    def __post_init__(self):
        self.gate.set()




class SyncManager:
    def __init__(self) -> None:
        self.fleet = None
        self.active: dict[str, Active] = {}
        self.next_search = {}
        self.scheduler: AsyncIOScheduler | None = None
        self.account_pools: dict[str, RotationPool] = {
            p: RotationPool(name=p) for p in pricing_engine.PLATFORMS
        }
        self.proxy_pool = RotationPool(name="proxy")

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
        if self.fleet and self.fleet.distributed:
            if self.fleet.pub.mode=="primary":
                self.trigger_sync("fx_only")
                if settings_service.get_settings()["daily_edge_enabled"]:
                    await self.fleet.dispatch("watchlist","all",[],["xianyu","pdd"])
            return
        self.trigger_sync("daily_all")

    async def stop(self) -> None:
        if self.scheduler:
            self.scheduler.shutdown(wait=False)
            self.scheduler = None
        stopping = list(self.active)
        tasks = [a.task for a in self.active.values() if a.task]
        for key in list(self.active):
            self.cancel_job(key)
        await asyncio.gather(*tasks, return_exceptions=True)
        for key in stopping:
            update_job(key,status="cancelled",message="服务重启")

    def cooldown(self, account=None):
        key = f"_pdd_until_{account}" if account else "_pdd_until"
        with transaction(write=False) as db:
            row = db.execute("SELECT value_json FROM app_settings WHERE key=?", (key,)).fetchone()
        return float(row[0]) if row else 0

    def cooldown_is_automatic(self, account):
        with transaction(write=False) as db:
            row = db.execute("SELECT value_json FROM app_settings WHERE key=?",
                             (f"_pdd_auto_resume_{account}",)).fetchone()
        return bool(row and row[0] == "true")

    def hold(self, a, seconds, account=None, automatic=False):
        until = max(time.time()+seconds, self.cooldown(account))
        key = f"_pdd_until_{account}" if account else "_pdd_until"
        with transaction() as db:
            db.execute("INSERT OR REPLACE INTO app_settings VALUES (?,?,?)",(key,str(until),now()))
            if account is not None:
                db.execute("INSERT OR REPLACE INTO app_settings VALUES (?,?,?)",
                           (f"_pdd_auto_resume_{account}",json.dumps(automatic),now()))
        if account is None:
            a.scope["until"] = until
            a.gate.clear()
        return until

    def schedule_next_search(self, platform, account):
        config = settings_service.get_settings()
        seconds = random.randint(config[platform+"_wait_min"], config[platform+"_wait_max"])
        self.next_search[platform, account] = time.monotonic() + seconds

    async def dispatch(self, a, account):
        while True:
            await a.gate.wait()
            if not a.uses_edge:
                return
            delay = self.next_search.get((a.platform,account),0) - time.monotonic()
            if delay <= 0:
                return
            await asyncio.sleep(delay)

    def busy(self, platform):
        return any(a.platform == platform and a.mode != "edge_login" for a in self.active.values())

    def local_busy(self, platform: str) -> bool:
        return any(
            a.platform == platform and a.mode != "edge_login" and not a.scope.get("fleet")
            for a in self.active.values()
        )

    def available_capacity(self, platform: str) -> int:
        if self.local_busy(platform):
            return 0
        settings = settings_service.get_settings()
        config = self.accounts()[platform]
        pool = self.account_pools[platform]
        pool.set_blacklist_ttl(int(settings.get("account_blacklist_ttl", 300)))
        pool.set_items(config["enabled_accounts"])
        login_busy = set()
        for a in self.active.values():
            if a.platform == platform and a.mode == "edge_login":
                login_busy.update(a.accounts)
        if platform == "pdd":
            login_busy.update(n for n in config["enabled_accounts"] if self.cooldown(n) > time.time())
        avail = pool.available_items(exclude=login_busy)
        return min(len(avail), int(settings.get("max_concurrent_accounts", 2)))

    def enqueue_fleet_kits(self, job_id: str, kit_ids: list[int], more: bool) -> int:
        a = self.active.get(job_id)
        if not a or a.cancel.is_set():
            return 0
        new_ids = []
        seen_new = set()
        for kid in kit_ids:
            if kid not in a.seen_kits and kid not in seen_new:
                new_ids.append(kid)
                seen_new.add(kid)
        if new_ids:
            kits = _select("kit_ids", "all", new_ids, [a.platform])
            a.queue.extend(kits)
            for k in kits:
                a.seen_kits.add(k["id"])
            a.scope["plan"] = list(a.seen_kits)
            update_job(job_id, total_items=len(a.seen_kits))
        a.stream_open = bool(more)
        a.work_event.set()
        self._report(job_id, a)
        return len(new_ids)

    def seal_fleet_job(self, job_id: str) -> None:
        a = self.active.get(job_id)
        if not a:
            return
        a.stream_open = False
        a.work_event.set()

    def _read_pool_state(
        self, platform: str, flags: dict[str, str] | None = None
    ) -> tuple[list[int], list[int]]:
        if flags is None:
            with transaction(write=False) as db:
                flags = dict(
                    db.execute(
                        "SELECT key,value_json FROM app_settings WHERE key GLOB '_acct_*'"
                    )
                )
        raw_pool = flags.get(f"_acct_{platform}_pool")
        stored_all: list[int] = []
        stored_enabled: list[int] | None = None
        if raw_pool:
            try:
                parsed = json.loads(raw_pool)
                if isinstance(parsed, dict):
                    stored_all = [
                        int(x) for x in parsed.get("accounts", [])
                        if goofish.is_valid_account(x)
                    ]
                    if isinstance(parsed.get("enabled"), list):
                        stored_enabled = [
                            int(x) for x in parsed["enabled"]
                            if goofish.is_valid_account(x)
                        ]
            except (TypeError, ValueError, json.JSONDecodeError):
                pass

        saved_accounts = goofish.list_saved_accounts(edge.ROOT, platform)
        if platform=="pdd" and stored_enabled is not None:
            saved_accounts = [1]
        all_set = {1, *stored_all, *saved_accounts}
        if stored_enabled is not None:
            all_set.update(stored_enabled)
        if flags.get(f"_acct_{platform}_ready") == "true" or flags.get(f"_acct_{platform}_second") == "true":
            all_set.add(2)
        all_accounts = sorted(all_set)

        if stored_enabled is not None:
            enabled_set = {x for x in stored_enabled if x in all_set}
            enabled = sorted(enabled_set)
        else:
            enabled = [1, 2] if flags.get(f"_acct_{platform}_second") == "true" else [1]
        return all_accounts, enabled

    def _save_pool_state(
        self, platform: str, all_accounts: list[int], enabled: list[int]
    ) -> tuple[list[int], list[int]]:
        enabled_norm = sorted({int(x) for x in enabled if goofish.is_valid_account(x)})
        all_norm = sorted(
            {1, *(int(x) for x in all_accounts if goofish.is_valid_account(x)), *enabled_norm}
        )
        payload = json.dumps({"accounts": all_norm, "enabled": enabled_norm})
        with transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO app_settings VALUES (?,?,?)",
                (f"_acct_{platform}_pool", payload, now()),
            )
            db.execute(
                "INSERT OR REPLACE INTO app_settings VALUES (?,?,?)",
                (f"_acct_{platform}_second", json.dumps(2 in enabled_norm), now()),
            )
        self.account_pools[platform].set_items(enabled_norm)
        return all_norm, enabled_norm

    def _register_and_enable_account(self, platform: str, account: int) -> None:
        all_accounts, enabled = self._read_pool_state(platform)
        if account not in all_accounts:
            all_accounts.append(account)
        if account not in enabled:
            enabled.append(account)
        self._save_pool_state(platform, all_accounts, enabled)
        self.account_pools[platform].clear_bad(account)

    def accounts(self):
        with transaction(write=False) as db:
            flags = dict(db.execute("SELECT key,value_json FROM app_settings WHERE key GLOB '_acct_*'"))
        blacklist_ttl = settings_service.get_settings().get("account_blacklist_ttl", 300)
        result = {}
        for p in pricing_engine.PLATFORMS:
            all_accounts, enabled = self._read_pool_state(p, flags)
            pool = self.account_pools[p]
            pool.set_blacklist_ttl(blacklist_ttl)
            pool.set_items(enabled)
            states = {n: goofish.login_state_summary(edge.ROOT, p, n) for n in all_accounts}
            ready = flags.get(f"_acct_{p}_ready") == "true" or states.get(2, {}).get("exists", False)
            result[p] = dict(
                second=2 in enabled,
                ready=ready,
                busy=self.busy(p),
                all_accounts=all_accounts,
                enabled_accounts=enabled,
                blacklist=pool.blacklist_status(),
                states=states,
            )
        return result

    def add_account(self, platform: str) -> dict:
        if platform not in pricing_engine.PLATFORMS:
            raise ValueError("平台无效")
        all_accounts, enabled = self._read_pool_state(platform)
        next_num = max(all_accounts, default=0) + 1
        if platform=="pdd":
            profiles = edge.ROOT / "data" / "profiles"
            while (profiles / f"pdd-{next_num}").exists():
                next_num += 1
        all_accounts.append(next_num)
        self._save_pool_state(platform, all_accounts, enabled)
        return self.accounts() | {"account": next_num}

    def toggle_account(self, platform: str, account: int, enabled_flag: bool) -> dict:
        if platform not in pricing_engine.PLATFORMS or not goofish.is_valid_account(account):
            raise ValueError("平台或账号无效")
        all_accounts, enabled = self._read_pool_state(platform)
        if account not in all_accounts:
            all_accounts.append(account)
        if enabled_flag:
            if account not in enabled:
                enabled.append(account)
        else:
            enabled = [n for n in enabled if n != account]
        self._save_pool_state(platform, all_accounts, enabled)
        return self.accounts()

    def remove_account(self, platform: str, account: int) -> dict:
        if platform not in pricing_engine.PLATFORMS or not goofish.is_valid_account(account):
            raise ValueError("平台或账号无效")
        if account == 1:
            raise ValueError("不能删除默认账号 1")
        self._check_accounts(platform, [account])
        path = goofish.state_file_path(edge.ROOT, platform, account)
        if path.is_file():
            path.unlink()
        all_accounts, enabled = self._read_pool_state(platform)
        flag = f"_acct_{platform}_ready" if account==2 else f"_acct_{platform}_acct_{account}"
        with transaction() as db:
            db.execute("DELETE FROM app_settings WHERE key=?", (flag,))
        all_accounts = [n for n in all_accounts if n != account]
        enabled = [n for n in enabled if n != account]
        self._save_pool_state(platform, all_accounts, enabled)
        self.account_pools[platform].clear_bad(account)
        return self.accounts()

    def clear_blacklist(self, platform: str, account: int | None = None) -> dict:
        if platform not in pricing_engine.PLATFORMS:
            raise ValueError("平台无效")
        if account is not None and not goofish.is_valid_account(account):
            raise ValueError("账号无效")
        self.account_pools[platform].clear_bad(account)
        return self.accounts()

    def import_login_state(self, platform: str, account: int, content: str) -> dict:
        if platform not in pricing_engine.PLATFORMS or not goofish.is_valid_account(account):
            raise ValueError("平台或账号无效")
        self._check_accounts(platform, [account])
        snapshot = goofish.parse_login_state_payload(content, platform)
        summary = goofish.save_login_state_dict(edge.ROOT, platform, account, snapshot)
        with transaction() as db:
            flag = f"_acct_{platform}_ready" if account == 2 else f"_acct_{platform}_main" if account == 1 else f"_acct_{platform}_acct_{account}"
            db.execute("INSERT OR REPLACE INTO app_settings VALUES (?,'true',?)", (flag, now()))
            if account == 1:
                db.execute("INSERT OR REPLACE INTO app_settings VALUES ('_edge_profile_ready','true',?)", (now(),))
        self._register_and_enable_account(platform, account)
        return summary

    def delete_login_state(self, platform: str, account: int) -> dict:
        if platform not in pricing_engine.PLATFORMS or not goofish.is_valid_account(account):
            raise ValueError("平台或账号无效")
        self._check_accounts(platform, [account])
        path = goofish.state_file_path(edge.ROOT, platform, account)
        if path.is_file():
            path.unlink()
        return goofish.login_state_summary(edge.ROOT, platform, account)

    def configure(self, platform, second):
        if second and not self.accounts()[platform]["ready"]:
            raise ValueError("请先登录账号 2 并确认")
        all_accounts, enabled = self._read_pool_state(platform)
        if second:
            if 2 not in all_accounts:
                all_accounts.append(2)
            if 2 not in enabled:
                enabled.append(2)
        else:
            enabled = [n for n in enabled if n != 2]
        self._save_pool_state(platform, all_accounts, enabled)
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
        if not goofish.is_valid_account(account):
            raise ValueError("账号编号无效")
        targets = pricing_engine.PLATFORMS if platform == "both" else [platform]
        for p in targets:
            self._check_accounts(p, [account])
        jobs = []
        for p in targets:
            active = Active("edge_login", True, platform=p, accounts={account})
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
                flag = f"_acct_{active.platform}_ready" if account == 2 else f"_acct_{active.platform}_main" if account == 1 else f"_acct_{active.platform}_acct_{account}"
                db.execute("INSERT OR REPLACE INTO app_settings VALUES (?,'true',?)", (flag, now()))
                if account == 1:
                    db.execute("INSERT OR REPLACE INTO app_settings VALUES ('_edge_profile_ready','true',?)",(now(),))
            self._register_and_enable_account(active.platform, account)
            update_job(key, status="completed", processed_items=1, message=f"账号 {account} 已确认登录")
        except asyncio.CancelledError:
            update_job(key, status="cancelled", message="已取消")
        except Exception as exc:
            update_job(key, status="failed", message=str(exc)[:250])

    def trigger_sync(self, mode, scope="watchlist", grade="all", kit_ids=None, platforms=None, start_paused=False, fleet=False, stream_open=False):
        settings = settings_service.get_settings()
        config = self.accounts()
        rotation_mode = settings.get("account_rotation_mode", "on_failure")
        max_concurrent = int(settings.get("max_concurrent_accounts", 2))
        blacklist_ttl = int(settings.get("account_blacklist_ttl", 300))
        pick_mode = "random" if rotation_mode == "random" else "round_robin"

        self.proxy_pool.set_blacklist_ttl(blacklist_ttl)
        self.proxy_pool.set_items(parse_proxy_pool(settings.get("proxy_pool", "")))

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
            use_browser = source == "edge_playwright"
            try:
                if self.busy(p):
                    raise ValueError("已有任务运行中")
                kits = _select(scope, grade, kit_ids or [], [p])
                if mode == "daily_all" and use_browser:
                    kits = [k for k in kits if k["is_watchlist"]]
                if not kits:
                    raise ValueError("关注清单为空" if scope=="watchlist" else "没有符合条件的模型")
                if use_browser:
                    enabled_accounts = config[p]["enabled_accounts"]
                    if not enabled_accounts:
                        raise ValueError("没有启用的账号，请在设置中添加或启用账号")
                    pool = self.account_pools[p]
                    pool.set_blacklist_ttl(blacklist_ttl)
                    pool.set_items(enabled_accounts)
                    available = pool.available_items()
                    if not available:
                        wait_sec = pool.soonest_available_in(enabled_accounts)
                        raise ValueError(f"所有启用账号均在冷却中，请约 {wait_sec} 秒后再试")
                    slot_count = (
                        min(len(available), max_concurrent)
                        if (fleet and stream_open)
                        else min(len(available), max_concurrent, len(kits))
                    )
                    chosen: list[int] = []
                    chosen_set: set[int] = set()
                    for _ in range(slot_count):
                        acct = pool.pick(mode=pick_mode, exclude=chosen_set)
                        if acct is None:
                            break
                        chosen.append(acct)
                        chosen_set.add(acct)
                    accounts = tuple(chosen)
                    self._check_accounts(p, accounts)
                else:
                    accounts = (1,)
                plans.append((p, source, accounts, kits))
            except ValueError as exc:
                skipped.append(("闲鱼" if p=="xianyu" else "拼多多")+"："+str(exc))
        jobs = []
        batch = str(uuid4())
        for p, source, accounts, kits in plans:
            info = dict(scope=scope, grade=grade, kit_ids=kit_ids or [], platforms=[p],
                        batch=batch, source=source, fleet=fleet, plan=[k["id"] for k in kits])
            a = Active(mode, source=="edge_playwright", platform=p,
                       accounts=set(accounts) if source=="edge_playwright" else set(), scope=info,
                       queue=deque(kits), seen_kits={k["id"] for k in kits},
                       stream_open=bool(fleet and stream_open))
            if start_paused:
                a.gate.clear()
            if source=="edge_playwright" and p=="pdd" and self.cooldown()>time.time():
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
        live = [w for w in workers if w["state"] not in ("done","failed","rotated")]
        state = final or ("paused" if not a.gate.is_set() else
                          "waiting_human" if live and all(w["state"] in ("verify","cooling") for w in live) else "running")
        valid = sum(w["valid"] for w in workers)
        filtered = sum(w["filtered"] for w in workers)
        priced_kits = sum(1 for o in a.kit_outcomes.values() if o.get("priced"))
        failed_kits = [
            {k: v for k, v in o.items() if k != "priced"}
            for o in a.kit_outcomes.values()
            if not o.get("priced")
        ]
        failed_kit_count = len(failed_kits)
        tick = time.monotonic()
        elapsed = a.scope.get("elapsed",0)
        if getattr(a,"last_tick",None) is not None:
            elapsed += tick-a.last_tick
        a.last_tick = tick if state=="running" else None
        a.scope["elapsed"] = elapsed
        info = a.scope | dict(
            workers=workers, searched=total, quotes=count, valid=valid, filtered=filtered,
            errors=errors, priced_kits=priced_kits, failed_kits=failed_kits, failed_kit_count=failed_kit_count,
        )
        base_msg = (
            f"已搜索 {total} · 原始报价 {count} · 云端核算"
            if a.scope.get("fleet")
            else f"已搜索 {total} · 原始报价 {count} · 有效报价 {valid} · 过滤数量 {filtered}"
        )
        outcome_msg = f" · 有效模型 {priced_kits}" + (f" · 未抓到 {failed_kit_count}" if failed_kit_count else "")
        message = base_msg + outcome_msg + (f" · {errors} 次异常" if errors else "")
        if a.platform=="pdd":
            reasons=list(dict.fromkeys(w.get("diagnostic") or w.get("prompt") for w in workers
                                       if w.get("diagnostic") or w.get("prompt")))
            if reasons:
                message+=" · "+" · ".join(reasons)
        if final=="failed":
            message += " · " + next((w["error"] for w in workers if w.get("error")), "部分模型未完成")
        if state=="paused":
            message += " · 已停止派发"
            if a.scope.get("until"):
                message += " · 拼多多繁忙，请稍后手动继续"
        return update_job(key, status=state, processed_items=total, current_platform=a.platform,
                          current_kit_id=current.get("kit"),current_kit_name=current.get("name",""),
                          scope_json=json.dumps(info,ensure_ascii=False),message=message)

    async def wait_for_browser_recovery(self, delay: float) -> None:
        await asyncio.sleep(delay)

    async def _run(self, key, a, source, accounts, kits, settings):
        if not a.queue and kits:
            a.queue.extend(kits)
            a.seen_kits.update(k["id"] for k in kits)
        queue = a.queue
        pool = self.account_pools[a.platform]
        rotation_mode = settings.get("account_rotation_mode", "on_failure")
        pick_mode = "random" if rotation_mode == "random" else "round_robin"
        blacklist_ttl = int(settings.get("account_blacklist_ttl", 300))
        proxy_list = parse_proxy_pool(settings.get("proxy_pool", ""))
        self.proxy_pool.set_blacklist_ttl(blacklist_ttl)
        self.proxy_pool.set_items(proxy_list)

        for n in accounts:
            a.workers[n] = dict(account=n, state="starting", kit=None, name="", done=0, quotes=0, valid=0, filtered=0, errors=0)
            a.confirms[n] = asyncio.Event()
        self._report(key,a)

        async def paced_dispatch(account, worker):
            if a.uses_edge:
                delay = self.next_search.get((a.platform,account),0)-time.monotonic()
                if delay>0:
                    worker.update(state="spacing",until=time.time()+delay)
                    self._report(key,a)
            await self.dispatch(a,account)
            if worker["state"]=="spacing":
                worker.pop("until",None)
                worker.update(state="running")

        async def worker(initial_account):
            current_acct = initial_account
            empty_streak = 0
            recovery_attempts = 0
            retry = None

            while not a.cancel.is_set():
                w = a.workers[current_acct]
                proxy = self.proxy_pool.pick(mode=pick_mode) if (a.uses_edge and proxy_list) else None
                rotate_reason = None
                rotate_proxy = False
                restart_reason = None
                browser_ready = False
                in_flight = None

                async def cool(until, reason, automatic=False):
                    a.confirms[current_acct].clear()
                    w.update(state="auto_cooling" if automatic else "cooling",
                             until=until, prompt=reason)
                    self._report(key, a)
                    if automatic:
                        # Timed cooldown applies only to this account. Cancellation
                        # interrupts the wait and a user pause still blocks dispatch.
                        while True:
                            remaining = max(until, self.cooldown(current_acct)) - time.time()
                            if remaining <= 0:
                                break
                            await asyncio.sleep(remaining)
                    else:
                        await a.confirms[current_acct].wait()
                    w.pop("until", None)
                    w.pop("prompt", None)
                    w.update(state="idle")
                    await a.gate.wait()
                    self._report(key, a)

                def verify(msg):
                    w.update(state="verify", prompt=msg)
                    self._report(key, a)

                try:
                    await a.gate.wait()
                    if a.uses_edge and a.platform == "pdd" and self.cooldown(current_acct) > time.time():
                        await cool(self.cooldown(current_acct), "账号处于冷却期",
                                   automatic=self.cooldown_is_automatic(current_acct))
                    async with AsyncExitStack() as stack:
                        if a.uses_edge:
                            if proxy is not None:
                                page = await stack.enter_async_context(
                                    edge.browser(a.platform, current_acct, proxy_server=proxy)
                                )
                            else:
                                page = await stack.enter_async_context(
                                    edge.browser(a.platform, current_acct)
                                )
                        else:
                            client = await stack.enter_async_context(httpx.AsyncClient(timeout=15))
                        browser_ready = True
                        failures = 0
                        while True:
                            if a.cancel.is_set():
                                break
                            if not queue and retry is None:
                                if not a.stream_open:
                                    break
                                w.update(state="idle", kit=None, name="")
                                self._report(key, a)
                                a.work_event.clear()
                                if not queue and retry is None and a.stream_open and not a.cancel.is_set():
                                    await _wait_any(a.work_event, a.cancel)
                                continue
                            await paced_dispatch(current_acct,w)
                            if a.cancel.is_set():
                                break
                            if not queue and retry is None:
                                continue
                            kit = retry if retry is not None else queue.popleft()
                            retry = None
                            in_flight = kit
                            w.update(state="running", kit=kit["id"], name=kit["name_zh"])
                            self._report(key, a)
                            terms = []
                            rows = []
                            successful = False
                            kit_error = ""
                            try:
                                options = catalog_service.search_terms(kit,a.platform) if "slug" in kit else [""]
                                for term in options[:(2 if a.platform=="pdd" else 3)]:
                                    if terms:
                                        if not a.uses_edge:
                                            await asyncio.sleep(1)
                                        await paced_dispatch(current_acct,w)
                                        if a.cancel.is_set():
                                            raise asyncio.CancelledError
                                    terms.append(term)
                                    w.update(keyword=term, level=len(terms), state="running")
                                    self._report(key,a)
                                    if a.uses_edge:
                                        build = catalog_service.build_xianyu_url if a.platform=="xianyu" else catalog_service.build_pdd_url
                                        url = build(term,kit["id"]) if term else kit[a.platform+"_url"]
                                        try:
                                            found = await edge.collect(
                                                page, url, verify, a.confirms[current_acct], a.cancel)
                                        finally:
                                            self.schedule_next_search(a.platform, current_acct)
                                    else:
                                        query = kit | {"search_keyword_"+a.platform:term}
                                        if source=="pdd_ddk":
                                            found = await pdd_ddk.fetch_kit_listings(query,settings,client)
                                        else:
                                            found = await third_party_api.fetch_kit_listings(query,a.platform,settings,client)
                                    rows.extend(found)
                                    if len(options)==1 or any(not pricing_engine.reject(
                                        dict(title=r.get("title") or "", condition_tag=r.get("condition_tag") or "",
                                             price_cny=r.get("price_cny") or 0,platform=a.platform,source_method=source),
                                        kit,settings) for r in found):
                                        break
                                successful = True
                                if a.uses_edge and a.platform=="pdd":
                                    empty_streak = 0 if rows else empty_streak+1
                                    if empty_streak>=3:
                                        empty_streak = 0
                                        retry = kit
                                        in_flight = None
                                        await cool(self.hold(a, 600, current_acct), "连续三次无结果，请检查搜索页")
                                        continue
                            except edge.pdd_monitor.SearchError as exc:
                                retry = kit
                                in_flight = None
                                restart_reason = str(exc)
                                w.update(error=restart_reason, diagnostic=restart_reason, errors=w["errors"]+1)
                                break
                            except edge.PlatformBusy as exc:
                                w["diagnostic"] = exc.reason
                                retry = kit
                                in_flight = None
                                empty_streak = 0
                                if exc.platform_wide:
                                    self.hold(a, exc.seconds)
                                    w.update(state="idle")
                                    self._report(key, a)
                                else:
                                    await cool(self.hold(a, exc.seconds, current_acct, automatic=True),
                                               exc.reason, automatic=True)
                                continue
                            except (goofish.LoginRequiredError, goofish.RiskControlError) as exc:
                                queue.appendleft(kit)
                                in_flight = None
                                rotate_reason = str(exc)[:140]
                                rotate_proxy = isinstance(exc, goofish.RiskControlError) and bool(proxy)
                                w.update(errors=w["errors"]+1, error=rotate_reason)
                                break
                            except Exception as exc:
                                failures += 1
                                kit_error = str(exc)[:140] or "采集异常"
                                w.update(errors=w["errors"]+1, error=kit_error)
                                if not a.uses_edge:
                                    a.kit_outcomes[kit["id"]] = dict(
                                        priced=False, kit_id=kit["id"], slug=kit.get("slug", ""),
                                        code=kit.get("code", ""), name_zh=kit.get("name_zh", ""),
                                        grade=kit.get("grade", ""), platform=a.platform, kind="error",
                                        raw=0, valid=0, filtered=0, reason=kit_error, keywords=list(terms),
                                    )
                                    in_flight = None
                                    raise
                                if a.platform == "pdd":
                                    retry = kit
                                    in_flight = None
                                    restart_reason = str(exc)[:160] or "浏览器操作异常"
                                    break
                                if failures >= 3 or "closed" in str(exc).lower():
                                    queue.appendleft(kit)
                                    in_flight = None
                                    rotate_reason = str(exc)[:140] or "连续异常"
                                    rotate_proxy = bool(proxy)
                                    break
                                rows = []
                            else:
                                failures = 0
                            if a.cancel.is_set():
                                raise asyncio.CancelledError
                            if successful:
                                recovery_attempts = 0
                                w.pop("recovery_attempt", None)
                                w.pop("diagnostic", None)
                                w.pop("prompt", None)
                            in_flight = None
                            stats = dict(raw=0, valid=0, filtered=0, top_reason="")
                            checkpoint = (key,kit["id"],json.dumps(terms,ensure_ascii=False))
                            if a.scope.get("fleet") and (successful or rows):
                                from ..publisher import public_item_url
                                from ..schemas import Listing
                                items = []
                                for raw in rows:
                                    item = Listing.model_validate(raw).model_dump()
                                    item["item_url"] = public_item_url(item["item_url"] or "", a.platform)
                                    items.append(item)
                                with transaction() as db:
                                    db.execute("INSERT OR REPLACE INTO fleet_outbox VALUES (?,?,?,?)",
                                               (key, kit["id"], date.today().isoformat(), json.dumps(items)))
                                    db.execute("INSERT OR IGNORE INTO sync_checks VALUES (?,?,?)",checkpoint)
                                stats["raw"] = len(items)
                                # Preview valid/filtered in memory so failed_kits is available immediately on collector.
                                preview_rows = [
                                    dict(
                                        title=item.get("title") or "",
                                        price_cny=item.get("price_cny") or 0,
                                        seller_name=item.get("seller_name") or "",
                                        item_url=item.get("item_url") or "",
                                        condition_tag=item.get("condition_tag") or "",
                                        platform=a.platform,
                                        source_method=source,
                                        batch_id="fleet_preview",
                                    )
                                    for item in items
                                ]
                                preview_valid = pricing_engine.clean(preview_rows, kit, settings) if preview_rows and "msrp_jpy" in kit and "match_tokens" in kit else []
                                preview_valid_count = len(preview_valid)
                                if preview_valid_count > 0:
                                    a.kit_outcomes[kit["id"]] = {"priced": True}
                                else:
                                    if not successful:
                                        kind, reason = "error", kit_error or "采集异常"
                                    elif not preview_rows:
                                        kind, reason = "no_raw", "未搜索到商品"
                                    else:
                                        kind = "filtered"
                                        reason = pricing_engine.summarize_filtered_reason(preview_rows) or f"原始 {len(preview_rows)} 条全部被过滤"
                                    a.kit_outcomes[kit["id"]] = dict(
                                        priced=False, kit_id=kit["id"], slug=kit.get("slug", ""),
                                        code=kit.get("code", ""), name_zh=kit.get("name_zh", ""),
                                        grade=kit.get("grade", ""), platform=a.platform, kind=kind,
                                        raw=len(preview_rows), valid=0, filtered=len(preview_rows),
                                        reason=reason, keywords=list(terms),
                                    )
                            elif successful and not rows:
                                with transaction() as db:
                                    db.execute("INSERT OR IGNORE INTO sync_checks VALUES (?,?,?)",checkpoint)
                                a.kit_outcomes[kit["id"]] = dict(
                                    priced=False, kit_id=kit["id"], slug=kit.get("slug", ""),
                                    code=kit.get("code", ""), name_zh=kit.get("name_zh", ""),
                                    grade=kit.get("grade", ""), platform=a.platform, kind="no_raw",
                                    raw=0, valid=0, filtered=0, reason="未搜索到商品", keywords=list(terms),
                                )
                            elif rows:
                                # Commit one result atomically before advancing the platform counter.
                                stats = pricing_engine.ingest_listings(kit["id"], a.platform, rows, source, checkpoint=checkpoint)["batch_stats"]
                                if a.uses_edge and current_acct==1 and not w.get("bound"):
                                    with transaction() as db:
                                        db.execute("INSERT OR REPLACE INTO app_settings VALUES ('_edge_profile_ready','true',?)", (now(),))
                                    w["bound"] = True
                                if stats["valid"] > 0:
                                    a.kit_outcomes[kit["id"]] = {"priced": True}
                                else:
                                    a.kit_outcomes[kit["id"]] = dict(
                                        priced=False, kit_id=kit["id"], slug=kit.get("slug", ""),
                                        code=kit.get("code", ""), name_zh=kit.get("name_zh", ""),
                                        grade=kit.get("grade", ""), platform=a.platform, kind="filtered",
                                        raw=stats["raw"], valid=0, filtered=stats["filtered"],
                                        reason=stats.get("top_reason") or f"原始 {stats['raw']} 条全部被过滤",
                                        keywords=list(terms),
                                    )
                            else:
                                a.kit_outcomes[kit["id"]] = dict(
                                    priced=False, kit_id=kit["id"], slug=kit.get("slug", ""),
                                    code=kit.get("code", ""), name_zh=kit.get("name_zh", ""),
                                    grade=kit.get("grade", ""), platform=a.platform, kind="error",
                                    raw=0, valid=0, filtered=0, reason=kit_error or "采集异常", keywords=list(terms),
                                )
                            w.update(done=w["done"]+1, quotes=w["quotes"]+stats["raw"],
                                     valid=w["valid"]+stats["valid"], filtered=w["filtered"]+stats["filtered"],
                                     kit=None, name="", state="idle")
                            self._report(key, a)
                    if not rotate_reason and not restart_reason:
                        w.update(state="done", kit=None, name="")
                        break
                except asyncio.CancelledError:
                    if a.cancel.is_set():
                        raise
                    if a.uses_edge and a.platform == "pdd" and (in_flight or retry or queue or a.stream_open):
                        retry = in_flight or retry
                        in_flight = None
                        restart_reason = "浏览器已关闭"
                        w.update(errors=w["errors"]+1, error=restart_reason)
                    else:
                        if in_flight is not None:
                            queue.appendleft(in_flight)
                            in_flight = None
                        if retry is not None:
                            queue.appendleft(retry)
                            retry = None
                        if a.uses_edge and queue:
                            rotate_reason = "浏览器已关闭"
                        else:
                            w.update(state="failed", kit=None, name="", errors=w["errors"]+1, error="浏览器已关闭")
                            break
                except Exception as exc:
                    error = str(exc)[:160] or "浏览器启动异常"
                    if a.uses_edge and a.platform == "pdd" and not browser_ready:
                        restart_reason = error
                        w.update(errors=w["errors"]+1, error=error)
                    else:
                        if retry is not None:
                            queue.appendleft(retry)
                            retry = None
                        w.update(state="failed", kit=None, name="", errors=w["errors"]+1, error=error)
                        break
                finally:
                    if not a.cancel.is_set():
                        self._report(key, a)

                if restart_reason and not a.cancel.is_set():
                    recovery_attempts += 1
                    if recovery_attempts > 3:
                        await cool(time.time(), "三次自动恢复失败，请检查浏览器或网络后继续")
                        recovery_attempts = 0
                    else:
                        # Keep the unfinished model reserved for this account. Close the
                        # old context before waiting and respect its next-search deadline.
                        delay = max(30 * 2 ** (recovery_attempts - 1),
                                    self.next_search.get((a.platform,current_acct),0)-time.monotonic())
                        w.update(state="recovering", until=time.time()+delay,
                                 recovery_attempt=recovery_attempts, prompt=restart_reason)
                        self._report(key, a)
                        await self.wait_for_browser_recovery(delay)
                    w.pop("until", None)
                    w.update(state="starting", prompt="")
                    await a.gate.wait()
                    self._report(key, a)
                    continue

                if rotate_reason and a.uses_edge and not a.cancel.is_set():
                    pool.mark_bad(current_acct, reason=rotate_reason, ttl=blacklist_ttl)
                    if rotate_proxy and proxy:
                        self.proxy_pool.mark_bad(proxy, reason=rotate_reason, ttl=blacklist_ttl)
                    has_more_work = bool(queue) or a.stream_open
                    replacement = pool.pick(mode=pick_mode, exclude=set(a.accounts)) if has_more_work else None
                    a.accounts.discard(current_acct)
                    if replacement is not None and has_more_work:
                        w.update(state="rotated", kit=None, name="",
                                 error=f"{rotate_reason}（已切换至账号 {replacement}）")
                        a.accounts.add(replacement)
                        a.workers[replacement] = dict(
                            account=replacement, state="starting", kit=None, name="",
                            done=0, quotes=0, valid=0, filtered=0, errors=0
                        )
                        a.confirms[replacement] = asyncio.Event()
                        current_acct = replacement
                        empty_streak = 0
                        self._report(key, a)
                        continue
                    w.update(state="failed", kit=None, name="", error=rotate_reason)
                    self._report(key, a)
                    break

        try:
            async with asyncio.TaskGroup() as group:
                for n in accounts:
                    group.create_task(worker(n))
            completed = sum(w["done"] for w in a.workers.values())
            failed = bool(queue) or completed < len(a.seen_kits)
            self._report(key, a, "failed" if failed else "completed")
        except asyncio.CancelledError:
            self._report(key, a, "cancelled")
        except Exception as exc:
            update_job(key, status="failed", message=str(exc)[:250])

    def pause_job(self, job_id):
        a = self.active.get(job_id)
        if not a or not a.workers or a.cancel.is_set() or get_job(job_id)["finished_at"]:
            raise ValueError("没有可暂停的采集任务")
        a.gate.clear()
        return self._report(job_id,a)

    def resume_job(self, job_id, account=None):
        a = self.active.get(job_id)
        if not a:
            old = get_job(job_id)
            scope = old["scope"]
            if scope.get("plan") and not scope.get("continued") and (
                old["status"]=="failed" or old["message"]=="服务重启"):
                with transaction(write=False) as db:
                    done = {r[0] for r in db.execute("SELECT kit FROM sync_checks WHERE job=?",(job_id,))}
                remaining = [i for i in scope["plan"] if i not in done]
                if not remaining:
                    return update_job(job_id,status="completed",message="全部模型已提交")
                mode = "auto" if scope["source"]=="third_party_api" else scope["source"]
                new = self.trigger_sync(mode,scope="kit_ids",kit_ids=remaining,platforms=scope["platforms"])
                scope["continued"] = new["id"]
                update_job(job_id,scope_json=json.dumps(scope),message="已续采剩余模型")
                return new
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

    def trigger_auto_on_open(self, platform: str = "xianyu", plan_only=False) -> dict:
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
        if plan_only:
            return {"missing":missing}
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
