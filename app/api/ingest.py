import csv
import math
from io import StringIO
from typing import Literal
from uuid import uuid4
from fastapi.responses import Response
import json
from collections import defaultdict
from datetime import date, datetime
from email import policy
from email.parser import BytesParser

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import Field, PositiveInt

from ..collectors.text_importer import parse_batch_file, parse_pasted_text
from ..db import find_kit, transaction, now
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


FIELDS = ("kit_slug", "kit_code", "name_zh", "platform", "capture_date", "captured_at",
          "source_method", "title", "price_cny", "seller_name", "item_url", "condition_tag",
          "status", "filter_reason")


def _cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "'")):
        return "'" + value
    return value


@router.get("/export")
def export_quotes(format: Literal["csv","json"]="csv", scope: Literal["valid","all"]="valid",
                  platform: Literal["all","xianyu","pdd"]="all"):
    with transaction(write=False) as db:
        rows = [dict(r) for r in db.execute("""
            SELECT k.slug AS kit_slug,k.code AS kit_code,k.name_zh,r.platform,r.capture_date,
                   r.captured_at,r.source_method,r.title,r.price_cny,r.seller_name,r.item_url,
                   r.condition_tag,r.status,r.filter_reason
            FROM raw_listings r JOIN kits k ON k.id=r.kit_id
            WHERE k.edition_type IN ('regular','pb_limited') AND (?='all' OR r.status='valid')
              AND (?='all' OR r.platform=?) ORDER BY r.captured_at,r.id
        """,(scope,platform,platform))]
    if not rows:
        raise ValueError("该范围暂无可导出的报价")
    if format=="csv":
        buf=StringIO(newline="")
        writer=csv.writer(buf,quoting=csv.QUOTE_ALL)
        writer.writerow(FIELDS)
        writer.writerows([_cell(r[k]) for k in FIELDS] for r in rows)
        body=buf.getvalue().encode("utf-8-sig")
    else:
        body=json.dumps(rows,ensure_ascii=False).encode()
    filename=f"gunpla-{platform}-{scope}-{date.today()}.{format}"
    return Response(body,media_type="text/csv" if format=="csv" else "application/json",
                    headers={"Content-Disposition":f'attachment; filename="{filename}"',
                             "Cache-Control":"no-store","X-Quote-Count":str(len(rows))})


def _merge(db, key, platform, day, listings, skip):
    existing=set()
    for r in db.execute("""SELECT title,price_cny,seller_name,item_url,condition_tag,captured_at
            FROM raw_listings WHERE kit_id=? AND platform=? AND capture_date=?""",(key,platform,day)):
        existing.add(tuple(r))
        existing.add(tuple(r)[:-1])
    batch=("verified:" if skip else "")+uuid4().hex
    added=0
    for item in listings:
        stamp=item.pop("captured_at",None)
        source=item.pop("source_method",None)
        if source not in ("edge_playwright","extension","third_party_api","pdd_ddk","manual","paste"):
            source="import"
        if stamp:
            dt=datetime.fromisoformat(str(stamp))
            if dt.date().isoformat()!=day:
                raise ValueError("采集时间与采集日期不一致")
            stamp=dt.isoformat()
        row=Listing.model_validate(item)
        if not row.price_cny or not math.isfinite(row.price_cny) or row.price_cny<=0:
            raise ValueError("报价须为大于零的数字")
        values=(row.title,row.price_cny,row.seller_name or "",row.item_url or "",row.condition_tag or "")
        if (values+(stamp,) if stamp else values) in existing:
            continue
        stamp=stamp or day+now()[10:]
        existing.update((values,values+(stamp,)))
        db.execute("""INSERT INTO raw_listings(kit_id,platform,capture_date,captured_at,source_method,
              title,price_cny,seller_name,item_url,condition_tag,status,batch_id)
              VALUES(?,?,?,?,?,?,?,?,?,?,'valid',?)""",(key,platform,day,stamp,source,*values,batch))
        added+=1
    return added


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
                    """SELECT id FROM kits WHERE edition_type IN ('regular','pb_limited') AND (? IS NULL OR slug=?)
                       AND (? IS NULL OR code=? COLLATE NOCASE)""",
                    (slug or None, slug, code or None, code),
                ).fetchall()
                if len(ids) != 1:
                    raise ValueError("模型编号不存在或不唯一")
                key = ids[0][0]
            day = date.fromisoformat(str(day or today)).isoformat()
            groups[key, day, row.pop("platform")].append(row)
        imported=0
        affected = {}
        for (key, day, platform), listings in groups.items():
            kit=find_kit(db,key)
            if source=="import":
                added=_merge(db,key,platform,day,listings,skip)
                if not added:
                    continue
                imported+=added
            else:
                pricing_engine.append_rows(db, key, platform, listings, source, day, skip)
                imported+=len(listings)
            affected[key,day]=kit
        results = []
        for (key, day), kit in affected.items():
            snaps = pricing_engine.aggregate_day(db, kit, day, settings)
            results.append(snaps["all"] | dict(matched_kit=kit, snapshots=snaps))
    if source=="import":
        return dict(imported=imported,skipped=len(rows)-imported,models=len({k for k,d in affected}))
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
