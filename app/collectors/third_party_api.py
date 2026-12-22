import math
from urllib.parse import quote, quote_plus

import httpx

ENDPOINTS = {"xianyu": "goodfish", "pdd": "pinduoduo"}


def is_configured(settings: dict) -> bool:
    return all((settings.get("third_party_api_" + part) or "").strip()
               for part in ("base", "key", "secret"))


def _listing(item: dict) -> dict:
    def first(*keys: str) -> str:
        return next((str(item[k]).strip() for k in keys
                     if item.get(k) is not None and str(item[k]).strip()), "")

    try:
        price = float(first("price", "promotion_price", "price_cny").lstrip("¥￥"))
    except ValueError:
        price = None  # Keep invalid prices for the audit pipeline.
    return dict(title=first("title"),
                price_cny=price if price is not None and math.isfinite(price) else None,
                seller_name=first("seller_nick", "shop_name", "nick"),
                item_url=first("detail_url", "url", "item_url"),
                condition_tag=first("condition_tag"))


async def fetch_kit_listings(
    kit: dict, platform: str, settings: dict, client: httpx.AsyncClient | None = None
) -> list[dict]:
    if platform not in ENDPOINTS:
        raise ValueError("未知平台")
    if not is_configured(settings):
        raise ValueError("请先配置第三方接口")
    if client is None:
        async with httpx.AsyncClient(timeout=15) as session:
            return await fetch_kit_listings(kit, platform, settings, session)

    base = settings["third_party_api_base"].strip().rstrip("/")
    key, secret = settings["third_party_api_key"], settings["third_party_api_secret"]
    params = dict(key=key, secret=secret, q=kit["search_keyword_" + platform], page=1)
    try:
        response = await client.get(f"{base}/{ENDPOINTS[platform]}/item_search/", params=params)
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, httpx.InvalidURL, RuntimeError, ValueError):
        # HTTP exceptions can include the full query string.
        raise RuntimeError("第三方接口请求失败或响应无效") from None
    if not isinstance(payload, dict):
        raise RuntimeError("第三方接口响应格式错误")
    success = (None, "", 0, "0", "0000", "success", "SUCCESS", "ok", "OK")
    errors = [str(payload[k]) for k in ("error_code", "error", "reason")
              if payload.get(k) not in success]
    if errors:
        message = "第三方接口错误：" + " ".join(errors)
        tokens = {form for s in (key, secret) for form in (s, quote(s, safe=""), quote_plus(s))}
        for token in sorted(tokens, key=len, reverse=True):
            message = message.replace(token, "***")
        raise RuntimeError(message)
    items = payload.get("items")
    rows = items.get("item") if isinstance(items, dict) else None
    if rows is None:
        rows = payload.get("data", [])
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise RuntimeError("第三方接口商品格式错误")
    return [_listing(row) for row in rows]
