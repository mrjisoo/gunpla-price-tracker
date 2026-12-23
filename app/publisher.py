"""Read committed snapshots without holding SQLite locks during network I/O."""
import asyncio
import logging
import os
import time
import tempfile
from dotenv import set_key
from .db import ROOT
from datetime import date
from functools import lru_cache
import json
from urllib.parse import urlsplit, parse_qs, urlencode

import httpx

from .db import now, transaction, unpack_kit
from .public_data import ModelPrice, Quote, PublicSample, SampleDeletion, sync_token
from .services.catalog_service import search_term
from .services.fx_service import rate_for
from .services.pricing_engine import confidence
from .services.settings_service import read_settings

log = logging.getLogger("uvicorn.error")


def public_item_url(value: str, platform: str) -> str:
    """Only publish canonical product links, stripping tracking and login parameters."""
    try:
        url = urlsplit(value)
        params = parse_qs(url.query)
        if platform == "xianyu" and url.hostname in ("www.goofish.com", "goofish.com") and url.path == "/item":
            host, path, key = "www.goofish.com", "/item", "id"
        elif platform == "pdd" and url.hostname in ("mobile.yangkeduo.com", "www.yangkeduo.com") and url.path in ("/goods.html", "/goods"):
            host, path, key = "mobile.yangkeduo.com", "/goods.html", "goods_id"
        else:
            return ""
        item_id = params.get(key, [""])[0]
        if url.scheme == "https" and item_id.isascii() and item_id.isdigit() and len(item_id) <= 32:
            return f"https://{host}{path}?{urlencode({key: item_id})}"
    except ValueError:
        pass
    return ""


def ensure_deletion_table(db) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS sample_deletions(
           id INTEGER PRIMARY KEY AUTOINCREMENT,
           slug TEXT NOT NULL,
           platform TEXT NOT NULL,
           capture_date TEXT NOT NULL,
           title TEXT NOT NULL DEFAULT '',
           price_cny REAL NOT NULL,
           seller_name TEXT NOT NULL DEFAULT '',
           item_url TEXT NOT NULL DEFAULT '',
           created_at TEXT NOT NULL)"""
    )


def record_sample_deletion(
    db,
    slug: str,
    platform: str,
    capture_date: str,
    title: str,
    price_cny: float,
    seller_name: str = "",
    item_url: str = "",
) -> None:
    ensure_deletion_table(db)
    clean_url = public_item_url(item_url or "", platform)
    db.execute(
        """INSERT INTO sample_deletions(slug, platform, capture_date, title, price_cny, seller_name, item_url, created_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (slug, platform, capture_date, title or "", float(price_cny), seller_name or "", clean_url, now()),
    )


@lru_cache(maxsize=100_000)
def sample_confidence(kit_json, title):
    return confidence(json.loads(kit_json), title)


def catalog():
    with transaction(write=False) as db:
        settings = read_settings(db)
        metric = settings["default_metric"]
        fx = rate_for(db, date.today().isoformat(), settings)
        if fx["source"] in ("manual", "fallback"):
            fx["fetched_at"] = fx["rate_date"]
        default_target = settings["global_target_suan"] if settings["buy_threshold_mode"] == "custom" else fx["suan_rate"]
        kits = {row["id"]: unpack_kit(row) for row in db.execute("SELECT * FROM kits WHERE edition_type IN ('regular','pb_limited')")}
        models = {}
        match_data = {}
        for key, kit in kits.items():
            models[key] = ModelPrice(
                metric=metric, quotes=[], fx=fx, target_suan=kit["target_suan"],
                default_target=default_target, xianyu_keyword=search_term(kit, "xianyu"),
                pdd_keyword=search_term(kit, "pdd"),
                **{field:kit[field] for field in ("slug","grade","edition_type","code","name_zh","name_en","series","msrp_jpy")})
            match_data[key] = json.dumps(kit, ensure_ascii=False, sort_keys=True)
        demo = set(map(tuple, db.execute("SELECT DISTINCT kit_id,capture_date FROM raw_listings WHERE source_method='demo'")))
        price_key = {"mainstream":"mainstream_price_cny","min":"min_price_cny","low_cluster":"low_cluster_avg_cny"}[metric]
        for row in db.execute("SELECT * FROM daily_price_snapshots ORDER BY snapshot_date DESC,platform"):
            key, day = row["kit_id"], row["snapshot_date"]
            if key not in models or (key, day) in demo:
                continue
            models[key].quotes.append(Quote(
                platform=row["platform"], day=day, updated_at=row["updated_at"],
                price=row[price_key], minimum=row["min_price_cny"],
                mainstream=row["mainstream_price_cny"], low_cluster=row["low_cluster_avg_cny"],
                fx_suan=row["fx_suan"], count=row["valid_count"], signal=row["buy_signal"]))
        for row in db.execute("""SELECT id,kit_id,platform,capture_date,captured_at,source_method,title,
            price_cny,seller_name,item_url,status,filter_reason,in_low_cluster
            FROM raw_listings ORDER BY kit_id,capture_date DESC,price_cny,platform,id"""):
            key, day = row["kit_id"], row["capture_date"]
            if key not in models or (key, day) in demo or row["platform"] not in ("xianyu","pdd"):
                continue
            fields = dict(row)
            fields.pop("kit_id")
            fields["item_url"] = public_item_url(row["item_url"], row["platform"])
            fields["confidence"], fields["evidence"] = sample_confidence(match_data[key], row["title"])
            models[key].samples.append(PublicSample(**fields))
    return {m.slug: m for m in models.values()}


class Publisher:
    def __init__(self):
        self.url = os.getenv("GUNPLA_CLOUD_URL", "").strip().rstrip("/")
        self.token = sync_token() if self.url else ""
        self.interval = max(1, int(os.getenv("GUNPLA_SYNC_SECONDS", "5")))
        self.enabled = bool(self.url) and os.getenv("GUNPLA_SYNC_ENABLED", "1").lower() not in ("0", "false", "off")
        try:
            self.validate(self.url, self.token, self.interval, self.enabled)
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc
        self.mode = os.getenv("GUNPLA_NODE_MODE","solo")
        self.name = os.getenv("GUNPLA_NODE_NAME","采集端")
        self.fleet = None
        self.task = None
        self.lock = asyncio.Lock()
        self.status = {"state": "disabled", "last_sync": None, "error": "", "full": False}
        self.known = {}
        self.checked = None

    @staticmethod
    def validate(address, token, interval, enabled):
        if not 1 <= interval <= 86400:
            raise ValueError("同步间隔应为 1 至 86400 秒")
        if not address and not enabled and not token:
            return
        url = urlsplit(address)
        if (not url.hostname or url.username is not None or url.password is not None or url.query or url.fragment
                or url.port == 0 or any(c.isspace() or c in "'\\$#" for c in address)
                or not (url.scheme == "https" or (url.scheme == "http" and
                        url.hostname in ("127.0.0.1", "localhost", "::1")))):
            raise ValueError("请输入 HTTPS 网站地址，仅本机支持 HTTP")
        if len(token) < 32 or not token.isascii() or not token.isprintable() or " " in token:
            raise ValueError("请填写至少 32 位的同步密钥")

    def config(self):
        return dict(self.status, url=self.url, enabled=self.enabled, interval=self.interval,
                    configured=bool(self.token),mode=self.mode,name=self.name)

    def resolve(self, data):
        address = data.url.strip().rstrip("/")
        token = data.token.get_secret_value().strip()
        if address == self.url and not token:
            token = self.token
        if address and not token:
            raise ValueError("更换上传网点时请填写该网点的密钥")
        self.validate(address, token, data.interval, data.enabled)
        return address, token

    def persist(self, address, token, interval, enabled, mode, name):
        values = {"GUNPLA_NODE_MODE": mode, "GUNPLA_NODE_NAME":name, "GUNPLA_CLOUD_URL": address, "GUNPLA_SYNC_TOKEN": token,
                  "GUNPLA_SYNC_SECONDS": str(interval), "GUNPLA_SYNC_ENABLED": "1" if enabled else "0"}
        env = ROOT / ".env"
        with tempfile.NamedTemporaryFile(dir=ROOT, delete=False) as f:
            tmp = ROOT / f.name
        try:
            if env.exists():
                tmp.write_bytes(env.read_bytes())
            for key, value in values.items():
                set_key(str(tmp), key, value)
            tmp.chmod(0o600)
            os.replace(tmp, env)
        finally:
            tmp.unlink(missing_ok=True)
        os.environ.update(values)

    async def configure(self, data):
        async with self.lock:
            if self.status["full"]:
                raise ValueError("全量同步中，请完成后再保存")
            address, token = self.resolve(data)
            if self.fleet and (self.fleet.jobs or (self.fleet.view.get("run") or {}).get("state") in ("running","paused")):
                raise ValueError("正在执行云端任务，请结束后再修改")
            self.persist(address, token, data.interval, data.enabled, data.mode, data.name)
            if self.fleet:
                await self.fleet.stop()
            self.mode, self.name = data.mode, data.name
            await self.stop()
            if address != self.url:
                self.status["last_sync"] = None
            self.url, self.token = address, token
            self.interval, self.enabled = data.interval, data.enabled
            self.checked = None
            self.status.update(state="disabled", error="", result="")
            self.start()
            return self.config()

    @staticmethod
    def client(url, token):
        return httpx.AsyncClient(base_url=url + "/", timeout=15, trust_env=False,
                                 headers={"Authorization": "Bearer " + token})

    @staticmethod
    async def manifest(client):
        result = await client.get("api/publication")
        result.raise_for_status()
        items = result.json()
        if not isinstance(items, dict) or any(not isinstance(v,str) or len(v)!=64 for v in items.values()):
            raise ValueError("无效的云端响应")
        return items

    @staticmethod
    def describe(exc):
        if isinstance(exc, httpx.HTTPStatusError):
            code = exc.response.status_code
            return {401:"密钥无效",409:"已有主采集端，请选择协作端",403:"没有同步权限",404:"未找到同步接口"}.get(code, f"云端返回 HTTP {code}")
        if isinstance(exc, httpx.TimeoutException):
            return "连接超时"
        if isinstance(exc, httpx.ConnectError):
            return "连接失败，请检查地址、网络和证书"
        return "同步异常 · " + type(exc).__name__

    def start(self):
        if self.enabled:
            self.status["state"] = "connecting"
            if self.fleet:
                self.fleet.start()
            if self.mode == "solo":
                self.task = asyncio.create_task(self.run())

    async def full(self):
        async with self.lock:
            if self.mode!="solo":
                raise ValueError("云端负责汇总，采集端无需全量同步")
            if self.status["full"] or not self.url:
                raise ValueError("请先保存网点并等待当前同步完成")
            await self.stop()
            self.status.update(full=True, state="uploading", error="", sent=0)
            self.task = asyncio.create_task(self.run(force=True))
            return self.config()

    async def stop(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    async def flush_deletions(self, client: httpx.AsyncClient | None = None) -> bool:
        with transaction() as db:
            ensure_deletion_table(db)
            rows = db.execute(
                """SELECT id, slug, platform, capture_date, title, price_cny, seller_name, item_url
                   FROM sample_deletions ORDER BY id LIMIT 100"""
            ).fetchall()
        if not rows:
            return True
        if not self.enabled or not self.url or not self.token:
            return False
        ids = [r["id"] for r in rows]
        payload = [
            SampleDeletion(
                slug=r["slug"],
                platform=r["platform"],
                capture_date=r["capture_date"],
                title=r["title"],
                price_cny=r["price_cny"],
                seller_name=r["seller_name"],
                item_url=r["item_url"],
            ).model_dump(mode="json")
            for r in rows
        ]
        try:
            if client is not None:
                response = await client.post("api/publication/delete-samples", json=payload)
            else:
                async with self.client(self.url, self.token) as session:
                    response = await session.post("api/publication/delete-samples", json=payload)
            response.raise_for_status()
        except Exception as exc:
            log.warning("删样同步失败 (%s)", self.describe(exc))
            return False
        placeholders = ",".join("?" for _ in ids)
        with transaction() as db:
            db.execute(f"DELETE FROM sample_deletions WHERE id IN ({placeholders})", ids)
        return True

    async def publish(self, client, force=False):
        await self.flush_deletions(client)
        if self.checked is None or time.monotonic() - self.checked >= 60:
            self.known = await self.manifest(client)
            self.checked = time.monotonic()

        models = await asyncio.to_thread(catalog)
        changes = [(m, m.digest()) for m in models.values()]
        changes = [(m, d) for m, d in changes if force or self.known.get(m.slug) != d]
        batch = []
        size = 0
        for model, digest in changes:
            payload = model.model_dump(mode="json")
            length = len(model.model_dump_json().encode("utf-8"))
            if batch and (len(batch) >= 20 or size + length > 3_000_000):
                await self.send_batch(client, batch)
                batch, size = [], 0
            batch.append((model.slug, digest, payload))
            size += length
        if batch:
            await self.send_batch(client, batch)
        if changes or force or not self.status["last_sync"]:
            self.status["last_sync"] = now()
        self.status.update(state="connected" if self.enabled else "disabled", error="")

    async def send_batch(self, client, batch):
        headers = {"X-Collector-Node": self.fleet.node} if self.fleet else {}
        response = await client.put("api/publication", headers=headers, json=[payload for _, _, payload in batch])
        response.raise_for_status()
        self.known.update({slug: digest for slug, digest, _ in batch})

        if self.status["full"]:
            self.status["sent"] += len(batch)

    async def run(self, force=False):
        delay = self.interval
        async with self.client(self.url, self.token) as client:
            while self.enabled or force:
                try:
                    await self.publish(client, force=force)
                    delay = self.interval
                except Exception as exc:
                    self.checked = None
                    error = self.describe(exc)
                    self.status.update(state="retrying" if self.enabled else "disabled", error=error)
                    log.warning("云端同步失败 (%s)", error)
                if force:
                    self.status.update(full=False, result=self.status["error"] or
                                       f"全量同步完成，共 {self.status['sent']} 款")
                    force = False
                    if not self.enabled:
                        return
                await asyncio.sleep(delay)
                if self.status["state"] == "retrying":
                    delay = min(max(self.interval, 60), delay * 2)
