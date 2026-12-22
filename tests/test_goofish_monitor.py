import asyncio
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.collectors import edge_playwright as edge, goofish_monitor as goofish
from app.main import app
from app.services import pricing_engine


def _sample_mtop_payload() -> dict:
    return {
        "api": "mtop.taobao.idlemtopsearch.pc.search",
        "ret": ["SUCCESS::调用成功"],
        "data": {
            "resultList": [
                {
                    "data": {
                        "item": {
                            "main": {
                                "targetUrl": "fleamarket://item?id=1001",
                                "exContent": {
                                    "itemId": "1001",
                                    "title": "万代 MG 00Q 量子高达 全新未拼",
                                    "price": [
                                        {"text": "当前价"},
                                        {"text": "¥"},
                                        {"text": "185"},
                                        {"text": ".5"},
                                    ],
                                    "userNickName": "胶佬一号",
                                    "fishTags": {
                                        "r1": {"tagList": [{"data": {"content": "包邮"}}]},
                                        "r2": {"tagList": [{"data": {"content": "全新未拆"}}]},
                                    },
                                },
                            }
                        }
                    }
                },
                # Duplicate itemId should be skipped.
                {
                    "data": {
                        "item": {
                            "main": {
                                "targetUrl": "fleamarket://item?id=1001",
                                "exContent": {
                                    "itemId": "1001",
                                    "title": "重复项",
                                    "price": [{"text": "¥185.5"}],
                                },
                            }
                        }
                    }
                },
                # "万" unit conversion and cpvLabels -> condition_tag.
                {
                    "data": {
                        "item": {
                            "main": {
                                "targetUrl": "fleamarket://item?id=1002",
                                "exContent": {
                                    "itemId": "1002",
                                    "title": "万代 PG 独角兽",
                                    "price": [{"text": "¥"}, {"text": "1.25万"}],
                                    "userNickName": "大卖家",
                                    "cpvLabels": [{"text": "全新"}, {"text": "未开封"}],
                                },
                            }
                        }
                    }
                },
                # Invalid zero price should be skipped.
                {
                    "data": {
                        "item": {
                            "main": {
                                "targetUrl": "fleamarket://item?id=1003",
                                "exContent": {
                                    "itemId": "1003",
                                    "title": "占位",
                                    "price": [{"text": "¥0"}],
                                },
                            }
                        }
                    }
                },
            ]
        },
    }


def test_parse_search_results_json_and_pricing_reject(db, kit):
    rows = goofish.parse_search_results_json(_sample_mtop_payload())
    assert len(rows) == 2

    first, second = rows
    assert first["price_cny"] == 185.5
    assert first["seller_name"] == "胶佬一号"
    assert first["item_url"] == "https://www.goofish.com/item?id=1001"
    assert "包邮" in first["condition_tag"] and "全新未拆" in first["condition_tag"]

    assert second["price_cny"] == 12500.0
    assert second["seller_name"] == "大卖家"
    assert "全新" in second["condition_tag"] and "未开封" in second["condition_tag"]

    # Ensure condition_tag carries "全新" into pricing_engine.reject when title omits it.
    row_for_reject = {
        "platform": "xianyu",
        "source_method": "edge_playwright",
        "batch_id": "abc",
        "title": "万代 PG 独角兽",
        "condition_tag": second["condition_tag"],
        "price_cny": second["price_cny"],
    }
    kit_obj = {
        "grade": "PG",
        "edition_type": "regular",
        "name_zh": "PG 独角兽",
        "msrp_jpy": 20000,
        "min_valid_suan": None,
        "max_valid_suan": None,
        "exclude_tokens": [],
        "match_tokens": [["独角兽"]],
    }
    settings = {
        "blacklist_keywords": [],
    }
    reason = pricing_engine.reject(row_for_reject, kit_obj, settings)
    assert "未标明全新" not in reason

    assert goofish.parse_search_results_json({"data": {"resultList": []}}) == []


def test_check_mtop_response_status():
    assert goofish.check_mtop_response_status({"ret": ["SUCCESS::调用成功"]}) == "ok"
    assert goofish.check_mtop_response_status({"ret": ["FAIL_SYS_USER_VALIDATE::哎哟喂"]}) == "risk"
    assert goofish.check_mtop_response_status({"ret": ["RGV587_ERROR::SM::被挤爆啦"]}) == "risk"
    assert goofish.check_mtop_response_status({"ret": ["FAIL_SYS_SESSION_EXPIRED::过期"]}) == "login"
    assert goofish.check_mtop_response_status({"ret": ["FAIL_SYS_TOKEN_EMPTY::令牌为空"]}) == "login"


def test_parse_login_state_playwright_and_extension_formats():
    future = int(time.time()) + 3600
    past = int(time.time()) - 3600

    pw_state = json.dumps(
        {
            "cookies": [
                {"name": "cookie2", "value": "sess123", "domain": ".goofish.com", "path": "/", "expires": -1, "httpOnly": True, "secure": True, "sameSite": "None"},
                {"name": "tracknick", "value": "user", "domain": ".goofish.com", "path": "/", "expires": future, "httpOnly": False, "secure": True, "sameSite": "Lax"},
                {"name": "old", "value": "expired", "domain": ".goofish.com", "path": "/", "expires": past},
                {"name": "other", "value": "ignore", "domain": ".example.com", "path": "/"},
            ],
            "origins": [],
        }
    )
    snap = goofish.parse_login_state_payload(pw_state, "xianyu")
    names = {c["name"] for c in snap["cookies"]}
    assert names == {"cookie2", "tracknick"}
    cookie2 = next(c for c in snap["cookies"] if c["name"] == "cookie2")
    assert "expires" not in cookie2
    assert cookie2["sameSite"] == "None" and cookie2["secure"] is True

    ext_state = json.dumps(
        {
            "cookies": [
                {"name": "cookie2", "value": "extsess", "domain": ".goofish.com", "path": "/", "sameSite": "no_restriction", "secure": False, "httpOnly": True},
                {"name": "csg", "value": "extcsg", "domain": ".goofish.com", "path": "/", "expirationDate": future, "sameSite": "unspecified"},
            ],
            "env": {
                "navigator": {"userAgent": "Mozilla/5.0 Chrome/131.0.0.0", "language": "zh-CN"},
                "screen": {"width": 1280, "height": 800, "devicePixelRatio": 2},
                "intl": {"timeZone": "Asia/Shanghai"},
            },
            "headers": {
                "User-Agent": "Mozilla/5.0 Chrome/131.0.0.0",
                "Accept": "*/*",
                "Cookie": "secret=1",
                "Sec-Fetch-Mode": "cors",
                "X-Custom-Header": "keep-me",
            },
            "storage": {"local": {"foo": "bar"}, "session": {"baz": "qux"}},
        }
    )
    ext_snap = goofish.parse_login_state_payload(ext_state, "xianyu")
    ext_cookie2 = next(c for c in ext_snap["cookies"] if c["name"] == "cookie2")
    assert ext_cookie2["sameSite"] == "None"
    assert ext_cookie2["secure"] is True
    assert "expires" not in ext_cookie2

    overrides = goofish.build_context_overrides(ext_snap)
    assert overrides["user_agent"] == "Mozilla/5.0 Chrome/131.0.0.0"
    assert overrides["locale"] == "zh-CN"
    assert overrides["timezone_id"] == "Asia/Shanghai"
    assert overrides["viewport"] == {"width": 1280, "height": 800}
    assert overrides["device_scale_factor"] == 2.0
    assert overrides["extra_http_headers"] == {"X-Custom-Header": "keep-me"}


def test_real_playwright_session_cookie_persists_across_relaunch(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(edge, "ROOT", tmp_path)
    monkeypatch.setenv("GUNPLA_HEADLESS", "1")
    future = int(time.time()) + 86400

    async def scenario():
        # First launch: set session cookie (cookie2) + persistent cookie (tracknick).
        async with edge.browser("xianyu", 1) as page:
            await page.route(
                "**/*",
                lambda r: r.fulfill(content_type="text/html; charset=utf-8", body="<body>ok</body>"),
            )
            await page.goto("https://www.goofish.com/")
            await page.context.add_cookies(
                [
                    {
                        "name": "cookie2",
                        "value": "session_token_abc",
                        "domain": ".goofish.com",
                        "path": "/",
                        "httpOnly": True,
                        "secure": True,
                        "sameSite": "Lax",
                    },
                    {
                        "name": "tracknick",
                        "value": "gunpla_user",
                        "domain": ".goofish.com",
                        "path": "/",
                        "expires": future,
                        "secure": True,
                        "sameSite": "Lax",
                    },
                ]
            )

        summary = goofish.login_state_summary(tmp_path, "xianyu", 1)
        assert summary["exists"] is True
        assert summary["has_auth"] is True
        assert summary["session_cookie_count"] >= 1

        # Second launch: confirm session cookie `cookie2` is restored automatically.
        async with edge.browser("xianyu", 1) as page:
            cookies = await page.context.cookies("https://www.goofish.com/")
            by_name = {c["name"]: c["value"] for c in cookies}
            assert by_name.get("cookie2") == "session_token_abc"
            assert by_name.get("tracknick") == "gunpla_user"

    asyncio.run(scenario())


def test_real_playwright_mtop_interception(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(edge, "ROOT", tmp_path)
    monkeypatch.setenv("GUNPLA_HEADLESS", "1")
    payload = _sample_mtop_payload()

    async def scenario():
        async with edge.browser("xianyu", 1) as page:
            async def handle_route(route):
                req_url = route.request.url
                if goofish.SEARCH_API_URL_PATTERN in req_url:
                    return await route.fulfill(
                        status=200,
                        content_type="application/json; charset=utf-8",
                        body=json.dumps(payload, ensure_ascii=False),
                    )
                if "/search" in req_url:
                    html = (
                        "<!doctype html><html><body>"
                        "<div id='empty'>no dom cards here</div>"
                        "<script>"
                        "fetch('https://h5api.m.goofish.com/h5/mtop.taobao.idlemtopsearch.pc.search/1.0/?q=MG+00Q');"
                        "</script></body></html>"
                    )
                    return await route.fulfill(
                        status=200, content_type="text/html; charset=utf-8", body=html
                    )
                return await route.fulfill(
                    status=200, content_type="text/html; charset=utf-8", body="<body>home</body>"
                )

            await page.route("**/*", handle_route)
            rows = await edge.collect(
                page,
                "https://www.goofish.com/search?q=MG+00Q",
                lambda msg: pytest.fail(f"Unexpected human prompt: {msg}"),
                asyncio.Event(),
                asyncio.Event(),
            )
            assert len(rows) == 2
            assert rows[0]["price_cny"] == 185.5
            assert "全新未拆" in rows[0]["condition_tag"]
            assert rows[1]["price_cny"] == 12500.0

    asyncio.run(scenario())


def test_login_state_api_endpoints(db, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(edge, "ROOT", tmp_path)
    monkeypatch.setenv("GUNPLA_SKIP_STARTUP_FX", "1")
    payload = json.dumps(
        {
            "cookies": [
                {
                    "name": "cookie2",
                    "value": "api_session_val",
                    "domain": ".goofish.com",
                    "path": "/",
                    "httpOnly": True,
                    "secure": True,
                    "sameSite": "Lax",
                }
            ]
        }
    )
    with TestClient(app) as client:
        # Initially no snapshot exists.
        accts = client.get("/api/sync/accounts").json()
        assert accts["xianyu"]["states"]["1"]["exists"] is False

        # Invalid JSON returns 422.
        bad = client.post(
            "/api/sync/login-state",
            json={"platform": "xianyu", "account": 1, "content": "{not-json"},
        )
        assert bad.status_code == 422

        # Valid import succeeds and never echoes cookie value.
        ok = client.post(
            "/api/sync/login-state",
            json={"platform": "xianyu", "account": 1, "content": payload},
        )
        assert ok.status_code == 200
        body = ok.json()
        assert body["exists"] is True and body["cookie_count"] == 1 and body["session_cookie_count"] == 1
        assert "api_session_val" not in ok.text
        assert client.get("/api/overview").json()["configured_sources"]["edge_profile_ready"] is True

        # Accounts API reports the snapshot summary.
        accts_after = client.get("/api/sync/accounts").json()
        assert accts_after["xianyu"]["states"]["1"]["has_auth"] is True
        assert "api_session_val" not in json.dumps(accts_after)

        # Delete removes the snapshot.
        deleted = client.delete("/api/sync/login-state?platform=xianyu&account=1")
        assert deleted.status_code == 200
        assert deleted.json()["exists"] is False
