import sqlite3
from fastapi.testclient import TestClient
from app.cloud import create_cloud


def test_cloud_leases_and_progress(tmp_path, monkeypatch):
    path=tmp_path/"cloud.db"
    monkeypatch.setenv("GUNPLA_CLOUD_DB", str(path))
    monkeypatch.setenv("GUNPLA_SYNC_TOKEN","x"*48)
    with TestClient(create_cloud()) as web:
        assert web.get("/api/fleet").status_code==401
        web.headers["Authorization"]="Bearer "+"x"*48

        def beat(node,reports=(),received=()):
            response=web.post("/api/fleet/beat",json=dict(node=node,name=node,primary=node=="a",
                capacity={"xianyu":1},reports=reports,received=received))
            assert response.is_success
            return response.json()

        beat("a")
        beat("b")
        run=web.post("/api/fleet/start",json={"targets":{"xianyu":["mg-gp01","mg-gp01fb","mg-gp02a","mg-super","mg-super"]}}).json()
        assert run["total"]==4
        first=beat("a")["assignments"][0]
        second=beat("b")["assignments"][0]
        assert not set(first["slugs"]).intersection(second["slugs"])
        url="/api/fleet/control/1/"
        assert web.post(url+"pause",json={}).json()["run"]["state"]=="paused"
        with sqlite3.connect(path) as db:
            db.execute("UPDATE units SET until=0 WHERE node='a'")
        assert beat("a")["assignments"]==[]
        web.post(url+"resume",json={})
        stale={"lease":first["lease"],"state":"completed","results":[]}
        retry=beat("a",[stale])["assignments"][0]
        assert retry["lease"]!=first["lease"]
        result=dict(slug=second["slugs"][0],day="2026-12-23",rows=[{"price_cny":1}],valid=1)
        report=dict(lease=second["lease"],state="running",results=[result])
        assert beat("b",[report])["done"]==1
        assert beat("b",[report])["done"]==1
        assert beat("a")["deliveries"]==[]
        with sqlite3.connect(path) as db:
            assert db.execute("SELECT raw,valid FROM units WHERE state='done'").fetchone()==(1,0)
            assert db.execute("SELECT COUNT(*) FROM raw_listings").fetchone()[0]==1
            payload=db.execute("SELECT payload FROM prices").fetchone()[0]
        assert web.put("/api/publication",content="["+payload+"]",headers={"Content-Type":"application/json"}).status_code==409
        web.post(url+"cancel",json={})
        assert not beat("b",[report])["assignments"]
        assert web.get("/api/fleet").json()["run"]["state"]=="cancelled"


def test_worker_without_primary_updates_market(tmp_path,monkeypatch):
    from datetime import date
    import json
    path=tmp_path/"cloud.db"
    monkeypatch.setenv("GUNPLA_CLOUD_DB",str(path))
    monkeypatch.setenv("GUNPLA_SYNC_TOKEN","x"*48)
    with TestClient(create_cloud()) as web:
        web.headers["Authorization"]="Bearer "+"x"*48
        with sqlite3.connect(path) as db:
            slug,name,msrp=db.execute("SELECT slug,name_zh,msrp_jpy FROM kits LIMIT 1").fetchone()
        node=dict(node="only",name="worker",primary=False,capacity={"pdd":1,"xianyu":1})
        web.post("/api/fleet/beat",json=node).raise_for_status()
        plan={"targets":{"pdd":[slug],"xianyu":[slug]},"scope":"missing_today"}
        web.post("/api/fleet/start",json=plan).raise_for_status()
        work=web.post("/api/fleet/beat",json=node).json()["assignments"]
        assert len(work)==2
        item=dict(title=name+" 全新未拼",price_cny=msrp*.05)
        result=dict(slug=slug,day=date.today().isoformat(),rows=[item,item],valid=99)
        node["reports"]=[dict(lease=w["lease"],state="completed",results=[result]) for w in work]
        for _ in range(2):
            data=web.post("/api/fleet/beat",json=node).json()
            assert data["done"]==2 and sum(g["valid"] for g in data["groups"])==2
        with sqlite3.connect(path) as db:
            payload=json.loads(db.execute("SELECT payload FROM prices WHERE slug=?",(slug,)).fetchone()[0])
            assert len(payload["samples"])==4
            assert {q["platform"]:q["count"] for q in payload["quotes"]}=={"all":2,"xianyu":1,"pdd":1}
        assert web.post("/api/fleet/start",json=plan).status_code==422
