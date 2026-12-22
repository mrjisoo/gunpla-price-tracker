import csv
import json
import re
from io import StringIO

from ..schemas import RawListingInput

PLATFORM = re.compile(r"拼多多|闲鱼|\bpdd\b|\bxianyu\b", re.I)
NUMBER = r"-?\d+(?:\.\d+)?"
MONEY = re.compile(rf"[¥￥]\s*({NUMBER})")
BARE = re.compile(rf"(?<!\S)({NUMBER})(?:元)?(?=\s|$)")


def _normalize(row: dict, default: str) -> dict:
    if not isinstance(row, dict):
        raise ValueError("报价必须为对象")
    data = dict(row)
    price = data.pop("price", None)
    price = data.get("price_cny", price)
    if isinstance(price, str):
        price = price.strip().lstrip("￥¥").rstrip("元").strip() or None
    data["price_cny"] = price
    platform = str(data.get("platform") or default).strip().lower()
    data["platform"] = {"闲鱼": "xianyu", "拼多多": "pdd"}.get(platform, platform)
    meta = {k: data.pop(k) for k in ("kit_id", "kit_slug", "kit_code", "capture_date") if k in data}
    if meta.get("kit_id"):
        if isinstance(meta["kit_id"], bool) or not str(meta["kit_id"]).isdigit():
            raise ValueError("模型 ID 必须为正整数")
        meta["kit_id"] = int(meta["kit_id"])
        if not 0 < meta["kit_id"] < 2**63:
            raise ValueError("无效模型 ID")
    return RawListingInput.model_validate(data).model_dump() | meta


def _table(text: str, default: str, batch=False) -> list[dict] | None:
    if text.startswith(("[", "{")):
        rows = json.loads(text)
        if not isinstance(rows, list):
            raise ValueError("请提供 JSON 数组")
    else:
        delimiter = "\t" if "\t" in text.partition("\n")[0] else ","
        reader = csv.DictReader(StringIO(text), delimiter=delimiter, skipinitialspace=True)
        reader.fieldnames = [k.strip().lower() for k in reader.fieldnames or []]
        if not {"price", "price_cny"}.intersection(reader.fieldnames):
            return None
        rows = reader
    result=[]
    for i,row in enumerate(rows,1):
        extra={}
        if batch and isinstance(row,dict):
            if "captured_at" in row and not text.startswith("["):
                row={k:(v[1:] if isinstance(v,str) and v.startswith("'") and v[1:].lstrip().startswith(("=","+","-","@","'")) else v)
                     for k,v in row.items()}
            for k in ("name_zh","status","filter_reason"):
                row.pop(k,None)
            for k in ("captured_at","source_method"):
                if k in row:
                    extra[k]=row.pop(k)
        try:
            result.append(_normalize(row,default)|extra)
        except ValueError as exc:
            raise ValueError(f"第 {i} 条报价字段或格式不正确") from exc
    return result


def parse_batch_file(content: str, filename: str = "") -> list[dict]:
    rows = _table(content.lstrip("\ufeff").strip(), "xianyu", batch=True)
    if not rows:
        raise ValueError("请提供带价格列的 CSV 或 JSON 数组")
    for i, row in enumerate(rows, 1):
        if not any(row.get(k) for k in ("kit_id", "kit_slug", "kit_code")):
            raise ValueError(f"第 {i} 条缺少模型标识")
    return rows


def parse_pasted_text(text: str, default_platform: str = "xianyu") -> list[dict]:
    text = text.lstrip("\ufeff").strip()
    rows = _table(text, default_platform)
    if rows is not None:
        return rows
    rows = []
    pending = []
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for i, line in enumerate(lines):
        match = MONEY.search(line)
        if not match:
            numbers = list(BARE.finditer(line))
            if not numbers or (i + 1 < len(lines) and MONEY.match(lines[i+1])
                               and not BARE.fullmatch(line)):
                pending.append(line)
                continue
            match = numbers[-1]
        title = " ".join([*pending, line[:match.start()], line[match.end():]]).strip()
        pending.clear()
        tag = PLATFORM.search(title)
        seller = ""
        if tag and not title[:tag.start()].strip() and match.start() == 0:
            seller = title[tag.end():].strip()
        rows.append(_normalize(dict(
            title=PLATFORM.sub("", title).strip(), price=match[1],
            seller_name=seller, platform=tag[0] if tag else default_platform,
        ), default_platform))
    if pending:
        rows.append(_normalize({"title": " ".join(pending)}, default_platform))
    return rows
