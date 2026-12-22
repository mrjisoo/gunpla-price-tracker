import hashlib
import time

import httpx

GATEWAY = "https://gw-api.pinduoduo.com/api/router"


def sign(params: dict, client_secret: str) -> str:
    body = "".join(f"{k}{v}" for k, v in sorted(params.items()))
    return hashlib.md5((client_secret + body + client_secret).encode()).hexdigest().upper()


def is_configured(settings: dict) -> bool:
    return all((settings.get(k) or "").strip() for k in ("pdd_client_id", "pdd_client_secret", "pdd_pid"))


async def fetch_kit_listings(
    kit: dict, settings: dict, client: httpx.AsyncClient | None = None
) -> list[dict]:
    if not is_configured(settings):
        raise ValueError("请先配置多多进宝 client_id、client_secret 和 PID")
    if client is None:
        async with httpx.AsyncClient(timeout=15) as session:
            return await fetch_kit_listings(kit, settings, session)
    params = dict(type="pdd.ddk.goods.search", client_id=settings["pdd_client_id"],
                  timestamp=int(time.time()), data_type="JSON", pid=settings["pdd_pid"],
                  keyword=kit["search_keyword_pdd"])
    params["sign"] = sign(params, settings["pdd_client_secret"])
    try:
        response = await client.post(GATEWAY, data=params)
        response.raise_for_status()
        payload = response.json()
        if "error_response" in payload:
            error = payload["error_response"]
            message = str(error.get("error_msg") or error.get("sub_msg") or "请求失败")
            raise RuntimeError("多多进宝: " + message.replace(settings["pdd_client_secret"], "***"))
        rows = []
        for item in payload["goods_search_response"]["goods_list"]:
            goods_id = item.get("goods_id")
            price = item.get("min_group_price")
            rows.append(dict(
                title=item.get("goods_name") or "",
                price_cny=(int(price) - int(item.get("coupon_discount") or 0)) / 100
                if price is not None else None,
                seller_name=item.get("mall_name") or "",
                item_url=f"https://mobile.yangkeduo.com/goods.html?goods_id={goods_id}" if goods_id else "",
            ))
        return rows
    except httpx.HTTPError as exc:
        raise RuntimeError("多多进宝网络请求失败") from exc
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise RuntimeError("多多进宝响应格式错误") from exc
