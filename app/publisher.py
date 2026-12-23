"""Read committed snapshots without holding SQLite locks during network I/O."""
import asyncio
import logging
import os
import time
from datetime import date, timedelta
from urllib.parse import urlsplit

import httpx

from .db import now, transaction
from .public_data import ModelPrice, Quote, sync_token
from .services.settings_service import read_settings

log = logging.getLogger("uvicorn.error")


def catalog():
    with transaction(write=False) as db:
        metric = read_settings(db)["default_metric"]
        price = {"mainstream": "mainstream_price_cny", "min": "min_price_cny",
                 "low_cluster": "low_cluster_avg_cny"}[metric]
        models = {row["id"]: ModelPrice(metric=metric, quotes=[], **{k: row[k] for k in row.keys() if k != "id"})
                  for row in db.execute("""SELECT id,slug,grade,code,name_zh,name_en,series,msrp_jpy
                                           FROM kits WHERE edition_type='regular'""")}
        since = (date.today() - timedelta(days=29)).isoformat()
        # Never publish a day whose aggregates include local demo listings.
        demo = set(map(tuple, db.execute("""SELECT DISTINCT kit_id,capture_date FROM raw_listings
                                             WHERE source_method='demo' AND capture_date>=?""", (since,))))
        for row in db.execute("""SELECT * FROM daily_price_snapshots
                                 WHERE snapshot_date>=? AND valid_count>0
                                 ORDER BY snapshot_date DESC,platform""", (since,)):
            key = row["kit_id"]
            day = row["snapshot_date"]
            if key not in models or (key, day) in demo or not row[price]:
                continue
            models[key].quotes.append(Quote(
                platform=row["platform"], day=day, updated_at=row["updated_at"],
                price=row[price], minimum=row["min_price_cny"], count=row["valid_count"],
                signal=row["buy_signal"]))
    return {m.slug: m for m in models.values()}


class Publisher:
    def __init__(self):
        self.url = os.getenv("GUNPLA_CLOUD_URL", "").strip().rstrip("/")
        self.task = None
        self.status = {"state": "disabled", "last_sync": None}
        self.known = {}
        self.checked = None
        if self.url:
            url = urlsplit(self.url)
            if (not url.hostname or url.username or url.password or url.query or url.fragment
                    or not (url.scheme == "https" or (url.scheme == "http" and
                            url.hostname in ("127.0.0.1", "localhost", "::1")))):
                raise RuntimeError("GUNPLA_CLOUD_URL 需要 HTTPS，只有回环地址可使用 HTTP")
            self.token = sync_token()
            self.interval = max(1, int(os.getenv("GUNPLA_SYNC_SECONDS", "5")))
            self.status["state"] = "connecting"

    def start(self):
        if self.url:
            self.task = asyncio.create_task(self.run())

    async def stop(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    async def publish(self, client):
        if self.checked is None or time.monotonic() - self.checked >= 60:
            result = await client.get("api/publication")
            result.raise_for_status()
            self.known = result.json()
            self.checked = time.monotonic()
            self.status["last_sync"] = now()
        models = await asyncio.to_thread(catalog)
        changes = [(m, m.digest()) for m in models.values()]
        changes = [(m, d) for m, d in changes if self.known.get(m.slug) != d]
        for i in range(0, len(changes), 20):
            batch = changes[i:i + 20]
            response = await client.put("api/publication", json=[
                m.model_dump(mode="json") for m, _ in batch])
            response.raise_for_status()
            self.known.update({m.slug: digest for m, digest in batch})
        if changes:
            self.status["last_sync"] = now()
        self.status["state"] = "connected"

    async def run(self):
        delay = self.interval
        async with httpx.AsyncClient(base_url=self.url + "/", timeout=15, trust_env=False,
                                     headers={"Authorization": "Bearer " + self.token}) as client:
            while True:
                try:
                    await self.publish(client)
                    delay = self.interval
                except Exception as exc:
                    self.checked = None
                    self.status["state"] = "retrying"
                    code = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
                    log.warning("云端同步失败 (%s)，%s 秒后重试", code, delay)
                await asyncio.sleep(delay)
                if self.status["state"] == "retrying":
                    delay = min(max(self.interval, 60), delay * 2)
