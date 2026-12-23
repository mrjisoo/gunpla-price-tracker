"""Public application. No collector routes, scheduler or browser dependencies."""
import hashlib
import json
import os
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from . import cloud_views
from . import fleet
from threading import BoundedSemaphore

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, SecretStr

from .db import ROOT, transaction
from .public_data import ModelPrice, SampleDeletion, sync_token

SCHEMA = """
CREATE TABLE IF NOT EXISTS version(id INTEGER PRIMARY KEY, changed INTEGER NOT NULL);
INSERT OR IGNORE INTO version VALUES(1,0);
CREATE TABLE IF NOT EXISTS users(
 id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, salt BLOB NOT NULL, password_hash BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(
 digest TEXT PRIMARY KEY, user_id INTEGER REFERENCES users(id), expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS prices(slug TEXT PRIMARY KEY, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS watches(
 user_id INTEGER REFERENCES users(id), slug TEXT REFERENCES prices(slug), PRIMARY KEY(user_id,slug));
CREATE TABLE IF NOT EXISTS attempts(ip TEXT NOT NULL, at INTEGER NOT NULL);
"""
COOKIE = "gunpla_session"
TTL = 14 * 86400
slots = BoundedSemaphore(2)


class Credentials(BaseModel):
    name: str = Field(pattern=r"^[a-zA-Z0-9_一-龥]{3,32}$")
    password: SecretStr = Field(min_length=10, max_length=128)


class Watch(BaseModel):
    slug: str
    enabled: bool


def session_id(request):
    return hashlib.sha256(request.cookies.get(COOKIE, "").encode()).hexdigest()


from . import cloud_pricing
from .db import init_db

def create_cloud():
    token = sync_token()
    path = Path(os.getenv("GUNPLA_CLOUD_DB") or ROOT / "data/cloud.db")
    static = ROOT / "app/static"

    @asynccontextmanager
    async def startup(app):
        init_db(path)
        with transaction(path) as db:
            db.executescript(SCHEMA + fleet.SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            cloud_pricing.setup(db)
            for unit in db.execute("SELECT * FROM units WHERE payload IS NOT NULL").fetchall():
                valid = cloud_pricing.merge(db,unit["platform"],fleet.Result.model_validate_json(unit["payload"]))
                if valid is not None:
                    db.execute("UPDATE units SET payload=NULL,valid=? WHERE id=?",(valid,unit["id"]))
        yield

    app = FastAPI(lifespan=startup, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, error):
        # Do not echo credentials or submitted payloads in validation errors.
        return JSONResponse({"detail": "输入格式不正确，请检查填写内容"}, 422)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        if request.method in {"POST", "PUT", "DELETE"} and (
            request.headers.get("content-type", "").split(";")[0] != "application/json"
            or request.headers.get("sec-fetch-site") == "cross-site"
        ):
            return JSONResponse({"detail": "请求格式不正确"}, 403)
        result = await call_next(request)
        if request.url.path.startswith("/api/"):
            result.headers["Cache-Control"] = "no-store"
        result.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
        result.headers["X-Content-Type-Options"] = "nosniff"
        return result

    def collector(request: Request):
        if not secrets.compare_digest(request.headers.get("authorization", "").encode(),
                                      ("Bearer " + token).encode()):
            raise HTTPException(401, "同步认证失败")

    app.include_router(fleet.router(path, collector))

    @app.get("/api/publication", dependencies=[Depends(collector)])
    def manifest():
        with transaction(path, write=False) as db:
            return {slug: hashlib.sha256(payload.encode()).hexdigest()
                    for slug, payload in db.execute("SELECT slug,payload FROM prices")}

    @app.put("/api/publication", dependencies=[Depends(collector)])
    def publish(models: list[ModelPrice], request: Request):
        if not 1 <= len(models) <= 20:
            raise HTTPException(422, "每批需包含 1 至 20 款模型")
        with transaction(path) as db:
            if any(db.execute("SELECT 1 FROM cloud_owned WHERE slug=?", (m.slug,)).fetchone() for m in models):
                raise HTTPException(409,"云端已接管报价，请切换为云端采集模式")
            db.executemany("""INSERT INTO prices VALUES(?,?) ON CONFLICT(slug)
                              DO UPDATE SET payload=excluded.payload""",
                           [(m.slug, m.model_dump_json()) for m in models])
            db.execute("UPDATE version SET changed=changed+1 WHERE id=1")
        return {"accepted": len(models)}

    @app.post("/api/publication/delete-samples", dependencies=[Depends(collector)])
    def delete_samples(items: list[SampleDeletion]):
        if not 1 <= len(items) <= 100:
            raise HTTPException(422, "每批需包含 1 至 100 条删样记录")
        with transaction(path) as db:
            removed = sum(cloud_pricing.delete_sample(db, item) for item in items)
        return {"deleted": removed}

    def account(db, request):
        return db.execute("""SELECT users.id,name FROM sessions JOIN users ON users.id=user_id
                             WHERE digest=? AND expires>?""", (session_id(request), time.time())).fetchone()

    @app.post("/api/register")
    @app.post("/api/login")
    def authenticate(body: Credentials, request: Request, response: Response):
        register = request.url.path == "/api/register"
        ip = request.client.host if request.client else "unknown"
        with transaction(path) as db:
            db.execute("DELETE FROM attempts WHERE at<?", (time.time()-60,))
            if db.execute("SELECT count(*) FROM attempts WHERE ip=?", (ip,)).fetchone()[0] >= 12:
                raise HTTPException(429, "尝试次数过多，请稍后重试")
            db.execute("INSERT INTO attempts VALUES (?,?)", (ip, time.time()))
            user = db.execute("SELECT * FROM users WHERE name=?", (body.name,)).fetchone()
        salt = user["salt"] if user else secrets.token_bytes(16)
        with slots:
            digest = hashlib.scrypt(body.password.get_secret_value().encode(), salt=salt,
                                    n=2**15, r=8, p=3, maxmem=64*1024*1024)
        with transaction(path) as db:
            if register:
                try:
                    uid = db.execute("INSERT INTO users(name,salt,password_hash) VALUES(?,?,?)",
                                     (body.name, salt, digest)).lastrowid
                except sqlite3.IntegrityError:
                    raise HTTPException(409, "用户名已被使用")
            elif user and secrets.compare_digest(user["password_hash"], digest):
                uid = user["id"]
            else:
                raise HTTPException(401, "用户名或密码错误")
            raw = secrets.token_urlsafe(32)
            db.execute("DELETE FROM sessions WHERE expires<=? OR digest=?", (time.time(), session_id(request)))
            db.execute("INSERT INTO sessions VALUES(?,?,?)",
                       (hashlib.sha256(raw.encode()).hexdigest(), uid, time.time()+TTL))
        local = request.url.hostname in ("localhost", "127.0.0.1", "::1", "testserver")
        response.set_cookie(COOKIE, raw, httponly=True, secure=not local or request.url.scheme=="https",
                            samesite="lax", max_age=TTL)
        return {"name": body.name}

    @app.post("/api/logout")
    def logout(request: Request, response: Response):
        with transaction(path) as db:
            db.execute("DELETE FROM sessions WHERE digest=?", (session_id(request),))
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.put("/api/watch")
    def watch(body: Watch, request: Request):
        with transaction(path) as db:
            user = account(db, request)
            if not user:
                raise HTTPException(401, "请先登录")
            if not db.execute("SELECT 1 FROM prices WHERE slug=?", (body.slug,)).fetchone():
                raise HTTPException(404, "未找到模型")
            db.execute("INSERT OR IGNORE INTO watches VALUES(?,?)" if body.enabled else
                       "DELETE FROM watches WHERE user_id=? AND slug=?", (user["id"], body.slug))
        return {"enabled": body.enabled}

    @app.get("/api/market")
    def market(request: Request, response: Response):
        with transaction(path, write=False) as db:
            user = account(db, request)
            stars = [r[0] for r in db.execute("SELECT slug FROM watches WHERE user_id=?",
                                              (user["id"],))] if user else []
            version = db.execute("SELECT changed FROM version WHERE id=1").fetchone()[0]
            signature = json.dumps([version, user["name"] if user else None, sorted(stars)])
            etag = '"' + hashlib.sha256(signature.encode()).hexdigest() + '"'
            if request.headers.get("if-none-match") == etag:
                return Response(status_code=304, headers={"ETag": etag})
            response.headers["ETag"] = etag
            models = []
            for row in db.execute("SELECT json_remove(payload,'$.samples') FROM prices"):
                item = json.loads(row[0])
                item.pop("samples", None)
                latest = {}
                for q in item.pop("quotes"):
                    if q.get("price") is not None and q.get("count", 0) > 0:
                        latest.setdefault(q["platform"], q)
                models.append(dict(item, latest=latest))
            return {"name": user["name"] if user else None, "stars": stars, "models": models}

    @app.get("/api/history")
    def history(slug: str):
        with transaction(path, write=False) as db:
            row = db.execute("SELECT payload FROM prices WHERE slug=?", (slug,)).fetchone()
            if not row:
                raise HTTPException(404, "未找到模型")
            return json.loads(row[0])["quotes"]

    def viewer(db, request):
        user = account(db, request)
        stars = set(r[0] for r in db.execute("SELECT slug FROM watches WHERE user_id=?", (user["id"],))) if user else set()
        return stars, user["name"] if user else None

    @app.get("/api/overview")
    def dashboard(request: Request):
        with transaction(path, write=False) as db:
            stars, name = viewer(db, request)
            return cloud_views.overview(cloud_views.models(db), stars, name)

    @app.get("/api/kits")
    def kits(request: Request, grade: str = "all", edition_type: Literal["all","regular","pb_limited"] = "all", platform: Literal["all","xianyu","pdd"] = "all",
             metric: Literal["min","mainstream","low_cluster"] | None = None, buy_only: bool = False,
             watchlist_only: bool = False, priced_only: bool = False, q: str = "",
             sort: Literal["suan_asc","suan_delta_asc","price_asc","drop_7d_desc","msrp_desc","code_asc"] = "suan_asc"):
        with transaction(path, write=False) as db:
            stars, _ = viewer(db, request)
            return cloud_views.list_kits(cloud_views.models(db),stars,grade,platform,metric,buy_only,watchlist_only,priced_only,q,sort,edition_type)

    def read_model(db, kit_id):
        model = cloud_views.model_by_id(db, kit_id)
        if model is None:
            raise HTTPException(404, "未找到模型")
        return model

    @app.get("/api/kits/{kit_id}")
    def detail(kit_id: int, request: Request):
        with transaction(path, write=False) as db:
            stars, _ = viewer(db, request)
            return cloud_views.project(read_model(db,kit_id),kit_id,stars)

    @app.get("/api/kits/{kit_id}/trend")
    def trend(kit_id: int, days: Literal["all","14","30","90"] = "30"):
        with transaction(path,write=False) as db:
            return cloud_views.trend(read_model(db,kit_id),days if days=="all" else int(days))

    @app.get("/api/kits/{kit_id}/samples")
    def samples(kit_id: int, date: str | None = None, platform: Literal["all","xianyu","pdd"] = "all"):
        with transaction(path,write=False) as db:
            return cloud_views.samples(read_model(db,kit_id),date,platform)

    @app.get("/")
    def home():
        return FileResponse(static / "cloud/index.html")

    @app.get("/static/{asset}")
    def shared_asset(asset: Literal["app.js","styles.css","hero.png","antenna.svg"]):
        return FileResponse(static / asset)

    app.mount("/static/vendor", StaticFiles(directory=static / "vendor"))
    app.mount("/static/covers", StaticFiles(directory=static / "covers"))
    app.mount("/ui", StaticFiles(directory=static / "cloud"))
    app.mount("/covers", StaticFiles(directory=static / "covers"))

    @app.get("/hero.png")
    def hero():
        return FileResponse(static / "hero.png")

    @app.get("/antenna.svg")
    def logo():
        return FileResponse(static / "antenna.svg")

    return app
