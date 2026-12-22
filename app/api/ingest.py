import json
from collections import defaultdict
from datetime import date
from email import policy
from email.parser import BytesParser

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import Field, PositiveInt

from ..collectors.text_importer import parse_batch_file, parse_pasted_text
from ..db import find_kit, transaction
from ..schemas import Listing, Model, Platform
from ..services import catalog_service, pricing_engine
from ..services.settings_service import read_settings

router = APIRouter(prefix="/api/ingest")


class Extension(Model):
    kit_id: PositiveInt | None = None
    query: str = ""
    page_url: str = ""
    platform: Platform
    listings: list[Listing] = Field(min_length=1)


class Manual(Listing):
    kit_id: PositiveInt
    platform: Platform = "xianyu"
    capture_date: date | None = None
    skip_title_match: bool = True


class Paste(Model):
    kit_id: PositiveInt
    text: str
    default_platform: Platform = "xianyu"
    platform: Platform | None = None
    capture_date: date | None = None
    skip_title_match: bool = False


@router.post("/browser-extension")
def extension(data: Extension) -> dict:
    key = data.kit_id
    if key is None:
        match = catalog_service.match_kit_by_query(data.query)
        if not match:
            raise ValueError("无法唯一匹配模型，请指定 kit_id")
        key = match["id"]
    return pricing_engine.ingest_listings(key, data.platform, data.listings, "extension")


@router.post("/manual")
def manual(data: Manual) -> dict:
    row = data.model_dump(include=set(Listing.model_fields))
    return pricing_engine.ingest_listings(data.kit_id, data.platform, [row], "manual",
                                          data.capture_date, data.skip_title_match)


def _import(rows: list[dict], source: str, skip: bool, paste: Paste | None = None) -> dict:
    if not rows:
        raise ValueError("没有报价")
    groups = defaultdict(list)
    today = date.today()
    with transaction() as db:
        settings = read_settings(db)
        for row in rows:
            key = row.pop("kit_id", None)
            slug = row.pop("kit_slug", None)
            code = row.pop("kit_code", None)
            day = row.pop("capture_date", None)
            if paste:
                key, day = paste.kit_id, paste.capture_date or day
            elif not key:
                ids = db.execute(
                    """SELECT id FROM kits WHERE (? IS NULL OR slug=?)
                       AND (? IS NULL OR code=? COLLATE NOCASE)""",
                    (slug or None, slug, code or None, code),
                ).fetchall()
                if len(ids) != 1:
                    raise ValueError("模型编号不存在或不唯一")
                key = ids[0][0]
            day = date.fromisoformat(str(day or today)).isoformat()
            groups[key, day, row.pop("platform")].append(row)
        affected = {}
        for (key, day, platform), listings in groups.items():
            affected[key, day] = find_kit(db, key)
            pricing_engine.append_rows(db, key, platform, listings, source, day, skip)
        results = []
        for (key, day), kit in affected.items():
            snaps = pricing_engine.aggregate_day(db, kit, day, settings)
            results.append(snaps["all"] | dict(matched_kit=kit, snapshots=snaps))
    summary = {k: sum(r[k] for r in results) for k in ("valid_count", "filtered_count")}
    return (results[0] if len(results)==1 else summary) | dict(imported=len(rows), results=results)


@router.post("/text")
def text(data: Paste) -> dict:
    rows = parse_pasted_text(data.text, data.platform or data.default_platform)
    return _import(rows, "paste", data.skip_title_match, data)


def _batch(body: bytes, content_type: str, skip: bool) -> dict:
    filename = ""
    if content_type.startswith("multipart/form-data"):
        header = f"Content-Type: {content_type}\r\n\r\n".encode()
        message = BytesParser(policy=policy.default).parsebytes(header + body)
        files = [part for part in message.iter_parts() if part.get_filename()]
        if len(files) != 1:
            raise ValueError("请上传一个报价文件")
        filename, body = files[0].get_filename(), files[0].get_payload(decode=True)
    content = body.decode("utf-8-sig")
    if content.lstrip().startswith("{"):
        data = json.loads(content)
        filename = data.get("filename", "")
        skip = data.get("skip_title_match", skip) is True
        content = data.get("content", data.get("listings", data.get("rows")))
        if not isinstance(content, str):
            content = json.dumps(content)
    return _import(parse_batch_file(content, filename), "import", skip)


@router.post("/batch")
async def batch(request: Request, skip_title_match: bool = False) -> dict:
    return await run_in_threadpool(_batch, await request.body(),
                                   request.headers.get("content-type", ""), skip_title_match)
