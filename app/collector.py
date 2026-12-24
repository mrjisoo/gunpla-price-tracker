import asyncio
import os
import sqlite3
from contextlib import asynccontextmanager
from datetime import date

from fastapi import FastAPI, Request, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, SecretStr, ValidationError

from .publisher import Publisher
from .fleet_client import FleetClient
from typing import Literal
from .api import ingest, kits, settings, sync
from .db import HOST, PORT, ROOT, init_db, transaction
from .services import catalog_service, fx_service
from .services.sync_service import manager

STATIC = ROOT / "app/static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    publisher = Publisher()
    init_db()
    catalog_service.seed_catalog_if_needed()
    with transaction(write=False) as db:
        cached = db.execute("SELECT 1 FROM fx_rates WHERE rate_date=?",
                            (date.today().isoformat(),)).fetchone()
    if not cached and os.getenv("GUNPLA_SKIP_STARTUP_FX") != "1":
        await asyncio.to_thread(fx_service.refresh_rate)
    manager.start()
    app.state.publisher = publisher
    publisher.fleet = FleetClient(publisher)
    manager.fleet = publisher.fleet
    publisher.start()
    try:
        yield
    finally:
        await publisher.fleet.stop()
        manager.fleet = None
        await manager.stop()
        await publisher.stop()


app = FastAPI(title="高达胶价雷达", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[f"http://{HOST}:{PORT}", f"http://localhost:{PORT}"],
    allow_origin_regex=r"(chrome|edge)-extension://[a-zA-Z0-9_-]+",
    allow_methods=["*"], allow_headers=["*"],
)
for module in (kits, ingest, settings, sync):
    app.include_router(module.router)


@app.exception_handler(KeyError)
async def missing(request: Request, error: KeyError):
    return JSONResponse({"detail": "模型或任务不存在"}, status_code=404)


@app.exception_handler(sqlite3.IntegrityError)
async def conflict(request: Request, error: sqlite3.IntegrityError):
    return JSONResponse({"detail": "数据冲突，请检查模型标识"}, status_code=409)


@app.exception_handler(ValueError)
async def invalid(request: Request, error: ValueError):
    detail = "输入格式错误" if isinstance(error, ValidationError) else str(error)
    return JSONResponse({"detail": detail}, status_code=422)


app.mount("/static", StaticFiles(directory=STATIC, check_dir=False), name="static")


@app.get("/")
def index():
    page = STATIC / "index.html"
    return FileResponse(page) if page.is_file() else {"status": "ok", "name": app.title}


@app.get("/api/publication")
def publication():
    return app.state.publisher.config()

class UploadSettings(BaseModel):
    url: str
    enabled: bool
    mode: Literal["solo","primary","worker"] = "solo"
    name: str = Field(default="采集端", min_length=1,max_length=40,pattern=r"^[a-zA-Z0-9一-龥 _.-]+$")
    interval: int
    token: SecretStr = SecretStr("")


def local_publisher(request: Request):
    origin = request.headers.get("origin")
    if (request.url.hostname not in ("127.0.0.1", "localhost", "::1", "testserver")
            or origin and origin != str(request.base_url).rstrip("/")
            or request.headers.get("content-type", "").split(";")[0] != "application/json"):
        raise HTTPException(403, "请在本地采集端操作")
    return request.app.state.publisher


@app.put("/api/publication")
async def save_publication(data: UploadSettings, request: Request):
    return await local_publisher(request).configure(data)


@app.post("/api/publication/test")
async def test_publication(data: UploadSettings, request: Request):
    publisher = local_publisher(request)
    address, token = publisher.resolve(data)
    if not address:
        raise ValueError("请填写上传网点")
    try:
        async with publisher.client(address, token) as client:
            items = await publisher.manifest(client)
    except Exception as exc:
        raise HTTPException(502, publisher.describe(exc)) from None
    return {"count": len(items)}


@app.post("/api/publication/full")
async def full_publication(request: Request):
    return await local_publisher(request).full()

@app.get("/api/fleet")
async def fleet_view(request: Request):
    pub=request.app.state.publisher
    view=dict(pub.fleet.view, mode=pub.mode,enabled=pub.enabled,error=pub.fleet.error,node=pub.fleet.node)
    failed=view.get("failed_kits")
    if isinstance(failed, list) and failed:
        with transaction(write=False) as db:
            id_map={r["slug"]: r["id"] for r in db.execute("SELECT slug, id FROM kits")}
        local_detail={}
        for job in sync.list_jobs(30):
            scope=job.get("scope") or {}
            if not scope.get("fleet"):
                continue
            for item in scope.get("failed_kits") or []:
                slug=item.get("slug")
                plat=item.get("platform")
                if slug and plat and (slug, plat) not in local_detail:
                    local_detail[(slug, plat)]=item
        enriched=[]
        for item in failed:
            copy=dict(item)
            slug=copy.get("slug")
            plat=copy.get("platform")
            if slug in id_map:
                copy["kit_id"]=id_map[slug]
            extra=local_detail.get((slug, plat))
            if extra:
                if extra.get("keywords") and not copy.get("keywords"):
                    copy["keywords"]=extra["keywords"]
                if extra.get("reason") and copy.get("kind") == "filtered":
                    copy["reason"]=extra["reason"]
            enriched.append(copy)
        view["failed_kits"]=enriched
    return view


@app.post("/api/fleet/{action}")
async def fleet_control(action: Literal["start","pause","resume","cancel"], data:dict, request:Request):
    pub=local_publisher(request)
    if not pub.fleet.distributed:
        raise ValueError("请先启用云端采集")
    if action=="start":
        plan=sync.Trigger.model_validate(data)
        return await pub.fleet.dispatch(plan.scope,plan.grade,plan.kit_ids,plan.platforms)
    return await pub.fleet.command(f"control/{int(data['id'])}/{action}",{})
