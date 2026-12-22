import asyncio
from urllib.parse import parse_qsl

import httpx
import pytest

from app.collectors import pdd_ddk, third_party_api
from app.collectors.text_importer import parse_batch_file, parse_pasted_text


def test_lines():
    rows = parse_pasted_text("万代 MG 自由2.0 全新未拼 ¥185\n自由2.0 182.5 拼多多\n180 闲鱼 某卖家")
    assert [r["price_cny"] for r in rows] == [185, 182.5, 180]
    assert rows[1]["title"] == "自由2.0" and rows[1]["platform"] == "pdd"
    assert rows[2]["seller_name"] == "某卖家"
    rows = parse_pasted_text("MG 自由 2.0\n￥185\nRG 牛高达\n¥ 150.25", "pdd")
    assert [(r["title"], r["price_cny"]) for r in rows] == [
        ("MG 自由 2.0", 185), ("RG 牛高达", 150.25)
    ]
    assert all(r["platform"] == "pdd" for r in rows)


@pytest.mark.parametrize("payload", [
    '\ufefftitle,price,platform,seller_name,item_url,condition_tag\n"MG,自由",185,pdd,A,https://a,新品',
    "title\tprice_cny\tplatform\tseller_name\titem_url\tcondition_tag\nMG,自由\t¥185\t拼多多\tA\thttps://a\t新品",
    '[{"title":"MG,自由","price":185,"platform":"pdd","seller_name":"A","item_url":"https://a","condition_tag":"新品"}]',
])
def test_tables(payload):
    assert parse_pasted_text(payload) == [dict(title="MG,自由", price_cny=185, platform="pdd",
                                             seller_name="A", item_url="https://a", condition_tag="新品")]


def test_batch():
    assert parse_batch_file("kit_id,title,price\n2,牛,130", "a.csv")[0]["kit_id"] == 2
    rows = parse_batch_file('[{"kit_slug":"a","price":0},{"kit_code":"b","price_cny":100}]')
    assert rows[0]["kit_slug"] == "a" and rows[1]["kit_code"] == "b"
    with pytest.raises(ValueError):
        parse_batch_file("title,price\n牛,130")


def test_ddk():
    assert pdd_ddk.sign({"b": 2, "a": 1}, "secret") == "EF16F26C937CF52AE6F85DF2FD08B24A"
    settings = dict(pdd_client_id="id", pdd_client_secret="secret", pdd_pid="pid")
    kit = {"search_keyword_pdd": "自由"}
    payload = {"goods_search_response": {"goods_list": [
        dict(goods_name="自由", goods_id=7, mall_name="A", min_group_price=20000, coupon_discount=1550)
    ]}}

    def handler(request):
        data = dict(parse_qsl(request.content.decode()))
        assert data["keyword"] == "自由" and data["type"] == "pdd.ddk.goods.search"
        assert data.pop("sign") == pdd_ddk.sign(data, "secret")
        assert "secret" not in data.values()
        return httpx.Response(200, json=payload)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(ValueError, match="配置"):
                await pdd_ddk.fetch_kit_listings(kit, {}, client)
            row, = await pdd_ddk.fetch_kit_listings(kit, settings, client)
            assert row["price_cny"] == 184.5 and row["seller_name"] == "A"
            assert row["item_url"].endswith("goods_id=7")
            payload["error_response"] = {"error_msg": "无权限"}
            with pytest.raises(RuntimeError, match="无权限"):
                await pdd_ddk.fetch_kit_listings(kit, settings, client)
    asyncio.run(run())


@pytest.mark.parametrize("platform,path", [("xianyu", "goodfish"), ("pdd", "pinduoduo")])
def test_gateway(platform, path):
    config = dict(third_party_api_base="https://example.org/", third_party_api_key="private-key",
                  third_party_api_secret="private/secret")
    kit = {"search_keyword_" + platform: "自由"}
    payload = ({"items": {"item": [dict(title="自由", price="185.50", seller_nick="A",
                                       detail_url="https://item", condition_tag="新品")]}}
               if platform == "xianyu" else
               {"data": [dict(title="自由", promotion_price=185.5, shop_name="A",
                              url="https://item", condition_tag="新品")]})

    def handler(request):
        assert request.url.path == f"/{path}/item_search/"
        assert dict(request.url.params) == dict(q="自由", page="1", key="private-key", secret="private/secret")
        return httpx.Response(200, json=payload)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            row, = await third_party_api.fetch_kit_listings(kit, platform, config, client)
            assert row == dict(title="自由", price_cny=185.5, seller_name="A",
                               item_url="https://item", condition_tag="新品")
            payload.update(error_code=401, error="private-key", reason="private/secret private%2Fsecret")
            with pytest.raises(RuntimeError, match="401") as exc:
                await third_party_api.fetch_kit_listings(kit, platform, config, client)
            assert "private" not in str(exc.value)
    asyncio.run(run())


def test_visible_edge_gate():
    from unittest.mock import AsyncMock, MagicMock

    from app.collectors import edge_playwright as edge

    async def run():
        page = MagicMock()
        page.goto = AsyncMock()
        page.url = "https://passport.goofish.com/login"
        page.locator.return_value.inner_text = AsyncMock(
            side_effect=["", "请登录 滑块", "万代 MG 自由2.0 正品支持扫码验证 全新未拼 ¥185"]
        )
        page.locator.return_value.filter.return_value.count = AsyncMock(return_value=0)
        page.evaluate = AsyncMock(return_value=[{"price_cny": 180}])
        resume, cancel = asyncio.Event(), asyncio.Event()
        calls = []
        url = "https://www.goofish.com/search?q=MG"

        def waiting(message):
            page.evaluate.assert_not_awaited()
            calls.append(message)
            page.url = url
            resume.set()

        assert await edge.collect(page, url, waiting, resume, cancel) == [{"price_cny": 180}]
        assert calls == [edge.PROMPT, edge.PROMPT]
        resume.clear()
        asyncio.get_running_loop().call_soon(cancel.set)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(edge.wait_for_human(resume, cancel), 1)

    asyncio.run(run())


def test_edge_empty_search_and_recommendation_exclusion():
    from pathlib import Path
    from unittest.mock import AsyncMock, MagicMock
    from playwright.sync_api import sync_playwright

    from app.collectors import edge_playwright as edge

    async def run():
        page = MagicMock()
        page.goto = AsyncMock()
        page.url = "https://www.goofish.com/search?q=MG"
        page.locator.return_value.inner_text = AsyncMock(
            return_value="综合 新降价 新发布 价格 小闲鱼没有找到你想要的宝贝~ 猜你喜欢 请登录"
        )
        page.locator.return_value.filter.return_value.count = AsyncMock(return_value=0)
        page.evaluate = AsyncMock(return_value=[{"price_cny": 99}])
        resume, cancel = asyncio.Event(), asyncio.Event()
        calls = []
        assert await edge.collect(page, page.url, calls.append, resume, cancel) == []
        assert calls == []
        page.evaluate.assert_not_awaited()

    asyncio.run(run())

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="msedge"
            if Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe").exists()
            else None
        )
        p = browser.new_page()
        p.set_content(
            """
            <a href="https://www.goofish.com/item?id=1"><div>万代 MG 尊者高达 全新未拆</div><span>¥155</span></a>
            <div>猜你喜欢</div>
            <a href="https://www.goofish.com/item?id=2"><div>无关动漫手办 全新</div><span>¥88</span></a>
            """
        )
        rows = p.evaluate(edge.CARDS)
        browser.close()
        assert len(rows) == 1 and rows[0]["price_cny"] == 155 and "尊者高达" in rows[0]["title"]
