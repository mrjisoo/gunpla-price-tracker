"""Cloud-owned collection queue. A lease identifies one attempt, never a local kit ID."""
import json
import time
from collections import Counter
from uuid import uuid4
from typing import Literal
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .db import transaction
from .cloud_pricing import merge
from .schemas import Listing

LEASE = 45
PLATFORMS = ("xianyu", "pdd")
SCHEMA = """
CREATE TABLE IF NOT EXISTS peers(
 node TEXT PRIMARY KEY, name TEXT, seen REAL, capacity TEXT, primary_node INTEGER);
CREATE TABLE IF NOT EXISTS fleet_runs(
 id INTEGER PRIMARY KEY, state TEXT, started REAL);
CREATE TABLE IF NOT EXISTS units(
 id INTEGER PRIMARY KEY, run INTEGER, platform TEXT, slug TEXT, node TEXT,
 lease TEXT, until REAL, state TEXT, attempts INTEGER DEFAULT 0,
 raw INTEGER DEFAULT 0, valid INTEGER DEFAULT 0, payload TEXT,
 UNIQUE(run,platform,slug));
CREATE INDEX IF NOT EXISTS units_run ON units(run,state);
"""


class Result(BaseModel):
    slug: str
    day: date
    rows: list[Listing]


class Report(BaseModel):
    lease: str
    state: Literal["running","pending","paused","waiting_human","completed","failed","cancelled"]
    results: list[Result] = []


class Heartbeat(BaseModel):
    node: str = Field(min_length=1,max_length=64)
    name: str = Field(min_length=1,max_length=60)
    primary: bool
    capacity: dict[str,int]
    reports: list[Report] = []
    received: list[int] = []


class Plan(BaseModel):
    scope: str = 'all'
    targets: dict[Literal["xianyu","pdd"],list[str]]


def latest(db):
    return db.execute("SELECT * FROM fleet_runs ORDER BY id DESC LIMIT 1").fetchone()


def expire(db, now):
    db.execute("""UPDATE units SET node=NULL,lease=NULL,state='queued'
        WHERE lease IS NOT NULL AND until<? AND state IN ('running','paused','waiting_human')""",(now,))


def summary(db, now):
    run = latest(db)
    peers = [dict(node=r["node"],name=r["name"],online=r["seen"]>=now-LEASE,
                  primary=bool(r["primary_node"]),capacity=json.loads(r["capacity"]))
             for r in db.execute("SELECT * FROM peers ORDER BY seen DESC")
             if r["seen"]>=now-LEASE or (run and db.execute(
                 "SELECT 1 FROM units WHERE run=? AND node=?", (run["id"],r["node"])).fetchone())]
    if not run:
        return dict(peers=peers,run=None)
    groups = [dict(row) for row in db.execute("""SELECT node,platform,state,count(*) AS n,
        sum(raw) AS raw,sum(valid) AS valid,
        sum(CASE WHEN valid > 0 THEN 1 ELSE 0 END) AS priced
        FROM units WHERE run=? GROUP BY node,platform,state""",(run["id"],))]
    counts = Counter()
    for row in groups:
        counts[row["state"]] += row["n"]
    total = sum(counts.values())
    if run["state"] in ("running","paused") and counts["done"]+counts["failed"]==total:
        db.execute("UPDATE fleet_runs SET state=? WHERE id=?",
                   ("failed" if counts["failed"] else "completed",run["id"]))
        run=latest(db)
    pending = db.execute("SELECT count(*) FROM units WHERE payload IS NOT NULL").fetchone()[0]
    priced_kits = sum(row["priced"] or 0 for row in groups if row["state"] == "done")
    failed_kits = [
        {
            "slug": r["slug"],
            "code": r["code"],
            "name_zh": r["name_zh"],
            "grade": r["grade"],
            "platform": r["platform"],
            "node": r["node"],
            "state": r["state"],
            "kind": "error" if r["state"] == "failed" else ("no_raw" if r["raw"] == 0 else "filtered"),
            "raw": r["raw"],
            "valid": r["valid"],
            "reason": "采集执行失败" if r["state"] == "failed" else ("未搜索到商品" if r["raw"] == 0 else f"原始 {r['raw']} 条全部被过滤"),
        }
        for r in db.execute(
            """SELECT u.slug, u.platform, u.node, u.state, u.raw, u.valid,
                      coalesce(k.code, '') AS code, coalesce(k.name_zh, u.slug) AS name_zh,
                      coalesce(k.grade, '') AS grade
               FROM units u LEFT JOIN kits k ON k.slug = u.slug
               WHERE u.run = ? AND (u.state = 'failed' OR (u.state = 'done' AND u.valid = 0))
               ORDER BY CASE WHEN u.state = 'failed' THEN 0 ELSE 1 END, u.id""",
            (run["id"],),
        ).fetchall()
    ]
    return dict(
        peers=peers, run=dict(run), groups=groups, total=total, done=counts["done"],
        pending_merge=pending, failed=counts["failed"], queued=counts["queued"],
        priced_kits=priced_kits,
        no_quote_count=sum(1 for x in failed_kits if x["state"] == "done"),
        failed_kits=failed_kits,
    )


def report_work(db, beat, report, now):
    rows = db.execute("SELECT * FROM units WHERE node=? AND lease=? AND state IN ('running','paused','waiting_human')",
                      (beat.node,report.lease)).fetchall()
    results = {r.slug:r for r in report.results}
    for row in rows:
        result = results.get(row["slug"])
        if result:
            valid = merge(db,row["platform"],result)
            db.execute("UPDATE units SET state=?,raw=?,valid=? WHERE id=?",
                       ("done" if valid is not None else "failed",len(result.rows),valid or 0,row["id"]))
        elif report.state in ("failed","completed","cancelled"):
            db.execute("UPDATE units SET state='failed',lease=NULL WHERE id=?", (row["id"],))
        else:
            state = "running" if report.state=="pending" else report.state
            db.execute("UPDATE units SET until=?,state=? WHERE id=?", (now+LEASE,state,row["id"]))


def claim(db, beat, run, now):
    assignments=[]
    regular_only = " AND slug NOT IN (SELECT slug FROM kits WHERE edition_type='pb_limited')"
    eligible = "" if beat.capacity.get("pb_limited") else regular_only
    online_peers = [
        (r["node"], json.loads(r["capacity"]))
        for r in db.execute("SELECT node, capacity FROM peers WHERE seen>=?", (now-LEASE,))
    ]
    for platform in PLATFORMS:
        busy = db.execute("""SELECT lease,slug FROM units WHERE node=? AND platform=?
            AND state IN ('running','paused','waiting_human') ORDER BY id""",(beat.node,platform)).fetchall()
        slots = max(0, int(beat.capacity.get(platform, 0)))
        target = max(2, slots * 2)
        regular_pending = db.execute(
            "SELECT count(*) FROM units WHERE run=? AND platform=? AND state='queued'" + regular_only,
            (run["id"],platform),
        ).fetchone()[0] if run else 0
        online = sum(cap.get(platform, 0) > 0 and bool(regular_pending or cap.get("pb_limited"))
                     for _, cap in online_peers)
        busy_nodes = {
            r[0] for r in db.execute(
                """SELECT DISTINCT node FROM units WHERE platform=? AND node IS NOT NULL
                   AND state IN ('running','paused','waiting_human')""",
                (platform,),
            )
        }
        other_idle = sum(
            1 for node, cap in online_peers
            if node != beat.node and cap.get(platform, 0) > 0 and node not in busy_nodes
            and bool(regular_pending or cap.get("pb_limited"))
        )
        if busy:
            lease = busy[0]["lease"]
            slugs = [r["slug"] for r in busy]
            if run and run["state"] == "running" and slots > 0 and len(busy) < target:
                pending = db.execute(
                    "SELECT count(*) FROM units WHERE run=? AND platform=? AND state='queued'" + eligible,
                    (run["id"], platform),
                ).fetchone()[0]
                add_cap = max(0, pending - other_idle) if other_idle > 0 else pending
                add_size = min(target - len(busy), add_cap)
                if add_size > 0:
                    batch = db.execute(
                        "SELECT id,slug FROM units WHERE run=? AND platform=? AND state='queued'" + eligible + " ORDER BY id LIMIT ?",
                        (run["id"], platform, add_size),
                    ).fetchall()
                    db.executemany(
                        """UPDATE units SET state='running',node=?,lease=?,until=?,attempts=attempts+1
                           WHERE id=?""",
                        [(beat.node, lease, now+LEASE, r["id"]) for r in batch],
                    )
                    slugs.extend(r["slug"] for r in batch)
            remaining = db.execute(
                "SELECT count(*) FROM units WHERE run=? AND platform=? AND state='queued'" + eligible,
                (run["id"], platform),
            ).fetchone()[0] if run else 0
            more = bool(run and run["state"] in ("running", "paused") and remaining > 0)
            assignments.append(dict(platform=platform, lease=lease, slugs=slugs, more=more))
            continue
        if not slots or not run or run["state"]!="running":
            continue
        pending = db.execute("SELECT count(*) FROM units WHERE run=? AND platform=? AND state='queued'" + eligible,
                             (run["id"],platform)).fetchone()[0]
        fair = (pending+max(online,1)-1)//max(online,1)
        size = min(target, fair)
        batch = db.execute("SELECT id,slug FROM units WHERE run=? AND platform=? AND state='queued'" + eligible + " ORDER BY id LIMIT ?",(run["id"],platform,size)).fetchall()
        if batch:
            lease=uuid4().hex
            db.executemany("""UPDATE units SET state='running',node=?,lease=?,until=?,attempts=attempts+1
                              WHERE id=?""",[(beat.node,lease,now+LEASE,r["id"]) for r in batch])
            remaining = pending - len(batch)
            assignments.append(dict(platform=platform,lease=lease,slugs=[r["slug"] for r in batch],more=remaining>0))
    return assignments


def router(path, auth):
    api=APIRouter(prefix="/api/fleet",dependencies=[Depends(auth)])

    @api.get("")
    def status():
        with transaction(path) as db:
            now=time.time()
            expire(db,now)
            return summary(db,now)

    @api.post("/start")
    def start(plan: Plan):
        with transaction(path) as db:
            now=time.time()
            run=latest(db)
            if run and run["state"] in ("running","paused"):
                raise HTTPException(409,"已有多端任务")
            capacities=[json.loads(r[0]) for r in db.execute("SELECT capacity FROM peers WHERE seen>=?",(now-LEASE,))]
            targets={(p,slug) for p,slugs in plan.targets.items() for slug in slugs}
            if plan.scope in ("missing_today","unpriced","priced"):
                priced, today = set(), set()
                for row in db.execute("""SELECT slug,json_extract(q.value,'$.platform') AS p,
                        json_extract(q.value,'$.price') AS price,json_extract(q.value,'$.day') AS day
                        FROM prices,json_each(payload,'$.quotes') q"""):
                    if row["price"] is not None:
                        priced.add((row["p"],row["slug"]))
                    if row["day"] == date.today().isoformat():
                        today.add((row["p"],row["slug"]))
                if plan.scope == "missing_today":
                    targets -= today
                elif plan.scope == "priced":
                    targets &= priced
                else:
                    targets -= priced
            if not targets:
                raise HTTPException(422,"没有符合条件的模型")
            pb_slugs = {r[0] for r in db.execute("SELECT slug FROM kits WHERE edition_type='pb_limited'")}
            for platform in {p for p,slug in targets if slug in pb_slugs}:
                if not any(c.get(platform,0)>0 and c.get("pb_limited") for c in capacities):
                    raise HTTPException(409,"暂无支持 PB 网限的采集端，请更新采集端")
            for platform in {p for p,_ in targets}:
                if not any(c.get(platform,0)>0 for c in capacities):
                    raise HTTPException(409,("闲鱼" if platform=="xianyu" else "拼多多")+"暂无空闲采集端")
            key=db.execute("INSERT INTO fleet_runs(state,started) VALUES('running',?)",(now,)).lastrowid
            db.executemany("INSERT INTO units(run,platform,slug,state) VALUES(?,?,?,'queued')",
                           [(key,p,s) for p,s in sorted(targets)])
            return summary(db,now)

    @api.post("/control/{key}/{action}")
    def control(key:int,action:Literal["pause","resume","cancel"]):
        with transaction(path) as db:
            state={"pause":"paused","resume":"running","cancel":"cancelled"}[action]
            if not db.execute("UPDATE fleet_runs SET state=? WHERE id=? AND state IN ('running','paused')",
                              (state,key)).rowcount:
                raise HTTPException(409,"任务已结束")
            if action=="cancel":
                db.execute("UPDATE units SET state='cancelled',lease=NULL WHERE run=? AND state NOT IN ('done','failed')",(key,))
            return summary(db,time.time())

    @api.post("/beat")
    def heartbeat(beat:Heartbeat):
        with transaction(path) as db:
            now=time.time()
            expire(db,now)
            db.execute("INSERT OR REPLACE INTO peers VALUES(?,?,?,?,?)",
                       (beat.node,beat.name,now,json.dumps(beat.capacity),int(beat.primary)))
            for report in beat.reports:
                report_work(db,beat,report,now)
            run=latest(db)
            work=claim(db,beat,run,now)
            return dict(summary(db,now),assignments=work,deliveries=[])
    return api
