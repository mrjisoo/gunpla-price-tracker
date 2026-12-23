"""Relay cloud assignments to the existing local browser scheduler."""
import asyncio
import json
import logging
import time
from uuid import uuid4

from .db import transaction, now
from .services.sync_service import manager, get_job, _select

log = logging.getLogger("uvicorn.error")
TERMINAL = {"completed","cancelled","failed"}


def identity():
    with transaction() as db:
        db.execute("CREATE TABLE IF NOT EXISTS fleet_outbox(job TEXT,kit INTEGER,day TEXT,rows_json TEXT,PRIMARY KEY(job,kit))")
        db.execute("INSERT OR IGNORE INTO app_settings VALUES('_fleet_node',?,?)",(uuid4().hex,now()))
        return db.execute("SELECT value_json FROM app_settings WHERE key='_fleet_node'").fetchone()[0]


def job_report(lease, job, slugs):
    if not job:
        return dict(lease=lease,state="failed",results=[])
    state=get_job(job)["status"]
    results=[]
    with transaction(write=False) as db:
        for row in db.execute("""SELECT k.slug,b.day,b.rows_json FROM fleet_outbox b
                               JOIN kits k ON b.kit=k.id WHERE b.job=?""",(job,)):
            if row["slug"] in slugs:
                results.append(dict(slug=row["slug"],day=row["day"],rows=json.loads(row["rows_json"])))
    return dict(lease=lease,state=state,results=results)


class FleetClient:
    def __init__(self,publisher):
        self.pub=publisher
        self.node=identity()
        self.jobs={}
        self.paused=set()
        self.last=0
        self.view={}
        self.error=""
        self.task=None

    def start(self):
        if self.pub.enabled and self.pub.mode!="solo":
            self.task=asyncio.create_task(self.loop())

    def cancel(self,lease):
        job,_=self.jobs.pop(lease)
        self.paused.discard(lease)
        if job and job in manager.active and get_job(job)["status"] not in TERMINAL:
            manager.cancel_job(job)

    async def stop(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task,return_exceptions=True)
        for lease in list(self.jobs):
            self.cancel(lease)
        self.view={}
        self.last=0
        self.error=""

    @property
    def distributed(self):
        return self.pub.enabled and self.pub.mode in ("primary","worker")

    async def dispatch(self, scope, grade, kit_ids, platforms):
        selection = "kit_ids" if scope=="missing_today" and kit_ids else scope if scope in ("kit_ids","watchlist","grade","regular","pb_limited") else "all"
        slugs = [k["slug"] for k in _select(selection,grade,kit_ids)]
        return await self.command("start", {"targets":{p:slugs for p in platforms}, "scope":scope})

    async def command(self, route, body):
        async with self.pub.client(self.pub.url,self.pub.token) as client:
            response=await client.post("api/fleet/"+route,json=body)
            if response.is_error:
                raise ValueError(response.json().get("detail","操作失败"))
            self.view=response.json()
            return self.view

    def apply(self, response):
        assignments={a["lease"]:a for a in response["assignments"]}
        paused=(response.get("run") or {}).get("state")=="paused"
        for lease in self.jobs.keys()-assignments.keys():
            self.cancel(lease)
        with transaction(write=False) as db:
            ids={r["slug"]:r["id"] for r in db.execute("SELECT slug,id FROM kits WHERE edition_type IN ('regular','pb_limited')")}
        for lease,work in assignments.items():
            more = bool(work.get("more", False) or paused)
            if lease not in self.jobs:
                keys=[ids[s] for s in work["slugs"] if s in ids]
                try:
                    job=manager.trigger_sync("auto",scope="kit_ids",kit_ids=keys,platforms=[work["platform"]],
                                             start_paused=paused,fleet=True,stream_open=more)
                    self.jobs[lease]=(job["id"],list(work["slugs"]))
                    if paused:
                        self.paused.add(lease)
                except ValueError:
                    self.jobs[lease]=(None,list(work["slugs"]))
                continue
            job, tracked = self.jobs[lease]
            new_slugs = [s for s in work["slugs"] if s not in tracked]
            if new_slugs:
                tracked.extend(new_slugs)
            if not job or job not in manager.active:
                continue
            new_keys = [ids[s] for s in new_slugs if s in ids]
            manager.enqueue_fleet_kits(job, new_keys, more=more)
            state=get_job(job)["status"]
            if paused and state=="running":
                manager.pause_job(job)
                self.paused.add(lease)
            elif not paused and lease in self.paused and state=="paused":
                self.paused.remove(lease)
                manager.resume_job(job)

    async def tick(self,client):
        primary=self.pub.mode=="primary"
        capacity={p:manager.available_capacity(p) for p in manager.accounts()}
        capacity["pb_limited"]=1
        reports=[job_report(lease,*job) for lease,job in self.jobs.items()]
        response=await client.post("api/fleet/beat",json=dict(node=self.node,name=self.pub.name,
            primary=primary,capacity=capacity,reports=reports))
        response.raise_for_status()
        data=response.json()
        self.last=time.monotonic()
        self.error=""
        with transaction() as db:
            for report in reports:
                job = self.jobs.get(report["lease"], (None,))[0]
                if job and report["results"]:
                    db.executemany("""DELETE FROM fleet_outbox WHERE job=? AND kit IN
                        (SELECT id FROM kits WHERE slug=?)""", [(job,r["slug"]) for r in report["results"]])
            db.execute("""DELETE FROM fleet_outbox WHERE job IN
                (SELECT id FROM sync_jobs WHERE status IN ('completed','failed','cancelled')) AND day<date('now','-1 day')""")
        self.apply(data)
        await self.pub.flush_deletions(client)
        data.pop("deliveries",None)
        data.pop("assignments")
        self.view=data
        self.pub.status.update(state="connected",error="",last_sync=now())

    async def loop(self):
        async with self.pub.client(self.pub.url,self.pub.token) as client:
            while True:
                try:
                    await self.tick(client)
                except Exception as exc:
                    self.error=self.pub.describe(exc)
                    log.warning("多端连接异常 %s",self.error)
                    if time.monotonic()-self.last>30:
                        for lease in list(self.jobs):
                            self.cancel(lease)
                        self.pub.status.update(state="retrying",error=self.error)
                await asyncio.sleep(3)
