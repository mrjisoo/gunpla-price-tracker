import asyncio
import os
import sqlite3
from contextlib import asynccontextmanager
from datetime import date

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from .publisher import Publisher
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
    publisher.start()
    try:
        yield
    finally:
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
    return app.state.publisher.status
