import asyncio
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.collectors import edge_playwright as edge, goofish_monitor as goofish
from app.main import app
from app.services import pricing_engine, settings_service, sync_service
from app.services.rotation_pool import RotationPool, parse_proxy_pool


def test_rotation_pool_round_robin_random_blacklist_and_proxy_parse():
    pool = RotationPool([1, 2, 3], blacklist_ttl=1, name="xianyu")

    assert [pool.pick("round_robin") for _ in range(5)] == [1, 2, 3, 1, 2]
    assert pool.pick("round_robin", exclude={1, 3}) == 2
    assert pool.pick("random", exclude={1, 2}) == 3
    assert pool.pick("round_robin", exclude={1, 2, 3}) is None

    until = pool.mark_bad(1, reason="expired", ttl=1)
    assert until > time.time()
    status = pool.blacklist_status()
    assert 1 in status and status[1]["reason"] == "expired"
    assert pool.available_items() == [2, 3]
    assert pool.soonest_available_in([1]) >= 1
    assert pool.soonest_available_in([1, 2]) == 0

    time.sleep(1.05)
    assert pool.available_items() == [1, 2, 3]
    assert pool.blacklist_status() == {}

    pool.mark_bad(2, reason="risk", ttl=60)
    pool.clear_bad(2)
    assert pool.available_items() == [1, 2, 3]

    pool.mark_bad(3, reason="risk", ttl=0)
    assert pool.available_items() == [1, 2, 3]

    proxies = parse_proxy_pool("http://127.0.0.1:7890, http://127.0.0.1:7891\nhttp://127.0.0.1:7890，socks5://127.0.0.1:1080;")
    assert proxies == [
        "http://127.0.0.1:7890",
        "http://127.0.0.1:7891",
        "socks5://127.0.0.1:1080",
    ]
    assert parse_proxy_pool("") == []
    assert parse_proxy_pool(None) == []


def test_unlimited_accounts_api_and_login_state_auto_enable(db, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(edge, "ROOT", tmp_path)
    monkeypatch.setenv("GUNPLA_SKIP_STARTUP_FX", "1")
    mgr = sync_service.manager
    mgr.account_pools["xianyu"].clear_bad()

    cookie_payload = json.dumps(
        {
            "cookies": [
                {
                    "name": "cookie2",
                    "value": "sess_multi_acct",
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
        # Add accounts 2, 3, 4 via account-pool API.
        for expected in (2, 3, 4):
            resp = client.post(
                "/api/sync/account-pool",
                json={"platform": "xianyu", "action": "add"},
            )
            assert resp.status_code == 200
            assert resp.json()["account"] == expected

        accts = client.get("/api/sync/accounts").json()
        assert accts["xianyu"]["all_accounts"] == [1, 2, 3, 4]
        assert accts["xianyu"]["enabled_accounts"] == [1]

        # Import login state directly for account 5 (not pre-added): auto-registers & enables & clears blacklist.
        mgr.account_pools["xianyu"].mark_bad(5, reason="test", ttl=300)
        imp = client.post(
            "/api/sync/login-state",
            json={"platform": "xianyu", "account": 5, "content": cookie_payload},
        )
        assert imp.status_code == 200
        assert imp.json()["has_auth"] is True

        accts = client.get("/api/sync/accounts").json()
        assert accts["xianyu"]["all_accounts"] == [1, 2, 3, 4, 5]
        assert accts["xianyu"]["enabled_accounts"] == [1, 5]
        assert "5" not in accts["xianyu"]["blacklist"]
        assert 5 not in accts["xianyu"]["blacklist"]

        # Toggle account 3 on.
        tog = client.post(
            "/api/sync/account-pool",
            json={"platform": "xianyu", "action": "toggle", "account": 3, "enabled": True},
        )
        assert tog.status_code == 200
        assert tog.json()["xianyu"]["enabled_accounts"] == [1, 3, 5]

        # Cannot remove default account 1.
        bad_rm = client.post(
            "/api/sync/account-pool",
            json={"platform": "xianyu", "action": "remove", "account": 1},
        )
        assert bad_rm.status_code == 409

        # Remove account 5 also deletes login state JSON.
        state_path = goofish.state_file_path(tmp_path, "xianyu", 5)
        assert state_path.is_file()
        rm = client.post(
            "/api/sync/account-pool",
            json={"platform": "xianyu", "action": "remove", "account": 5},
        )
        assert rm.status_code == 200
        assert not state_path.exists()
        assert 5 not in rm.json()["xianyu"]["all_accounts"]

        # Save a directory under profiles/xianyu-7 and ensure list_saved_accounts detects it.
        (tmp_path / "data" / "profiles" / "xianyu-7").mkdir(parents=True)
        assert 7 in goofish.list_saved_accounts(tmp_path, "xianyu")


def test_rotation_on_failure_requeues_and_completes_all_kits(db, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(edge, "ROOT", tmp_path)
    settings_service.update_settings(
        {
            "account_rotation_mode": "on_failure",
            "max_concurrent_accounts": 1,
            "account_blacklist_ttl": 300,
            "proxy_pool": "",
        }
    )

    mgr = sync_service.SyncManager()
    mgr._save_pool_state("xianyu", [1, 2, 3], [1, 2, 3])
    # Prime round-robin cursor so account 1 starts.
    mgr.account_pools["xianyu"]._cursor = 0

    kits = [
        {
            "id": i,
            "name_zh": f"测试模型{i}",
            "xianyu_url": f"https://www.goofish.com/search?q=kit{i}",
            "pdd_url": f"https://mobile.yangkeduo.com/search_result.html?search_key=kit{i}",
            "is_watchlist": True,
        }
        for i in range(1, 5)
    ]

    completed_by: list[tuple[int, str]] = []
    failed_once = {"acct1": False}

    @asynccontextmanager
    async def fake_browser(platform, account):
        page = MagicMock()
        page._tracker_platform = platform
        page._tracker_account = account
        yield page

    async def fake_collect(page, url, verify, resume, cancel):
        acct = page._tracker_account
        if acct == 1 and not failed_once["acct1"]:
            failed_once["acct1"] = True
            raise goofish.LoginRequiredError("无头模式下检测到闲鱼登录失效")
        completed_by.append((acct, url))
        return [{"title": "测试商品", "price_cny": 100.0, "item_url": url}]

    async def no_delay():
        return None

    monkeypatch.setattr(edge, "browser", fake_browser)
    monkeypatch.setattr(edge, "collect", fake_collect)
    monkeypatch.setattr(edge, "delay", no_delay)
    monkeypatch.setattr(mgr, "schedule_next_search", lambda *_: None)
    monkeypatch.setattr(
        pricing_engine,
        "ingest_listings",
        lambda kit_id, platform, rows, source, checkpoint=None: {
            "batch_stats": {"raw": len(rows), "valid": len(rows), "filtered": 0}
        },
    )
    monkeypatch.setattr(sync_service, "_select", lambda *args, **kwargs: kits)

    async def scenario():
        job = mgr.trigger_sync(
            mode="edge_playwright",
            scope="watchlist",
            platforms=["xianyu"],
        )
        active = mgr.active[job["id"]]
        await active.task
        final = sync_service.get_job(job["id"])
        assert final["status"] == "completed", final["message"]
        assert final["processed_items"] == 4
        assert len(completed_by) == 4
        assert sorted(u for _, u in completed_by) == sorted(k["xianyu_url"] for k in kits)
        # Account 1 should be blacklisted after LoginRequiredError; account 2 took over.
        assert 1 in mgr.account_pools["xianyu"].blacklist_status()
        assert all(acct == 2 for acct, _ in completed_by)
        assert final["scope"]["workers"][0]["state"] == "rotated"

        # If all enabled accounts are blacklisted, trigger_sync raises with remaining seconds.
        mgr.account_pools["xianyu"].mark_bad(2, "test", ttl=120)
        mgr.account_pools["xianyu"].mark_bad(3, "test", ttl=120)
        with pytest.raises(ValueError, match="冷却中"):
            mgr.trigger_sync(mode="edge_playwright", scope="watchlist", platforms=["xianyu"])

    asyncio.run(scenario())


def test_proxy_rotation_marks_proxy_bad_on_risk_control(db, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(edge, "ROOT", tmp_path)
    settings_service.update_settings(
        {
            "account_rotation_mode": "round_robin",
            "max_concurrent_accounts": 1,
            "account_blacklist_ttl": 180,
            "proxy_pool": "http://127.0.0.1:8001, http://127.0.0.1:8002",
        }
    )

    mgr = sync_service.SyncManager()
    mgr._save_pool_state("xianyu", [1, 2], [1, 2])
    used_proxies: list[tuple[int, str | None]] = []

    kits = [
        {
            "id": 10,
            "name_zh": "风控测试模型",
            "xianyu_url": "https://www.goofish.com/search?q=risk10",
            "pdd_url": "https://mobile.yangkeduo.com/search_result.html?search_key=risk10",
            "is_watchlist": True,
        }
    ]

    @asynccontextmanager
    async def fake_browser(platform, account, proxy_server=None):
        used_proxies.append((account, proxy_server))
        page = MagicMock()
        page._tracker_account = account
        yield page

    async def fake_collect(page, url, verify, resume, cancel):
        if page._tracker_account == 1:
            raise goofish.RiskControlError("风控触发")
        return [{"title": "正常商品", "price_cny": 120.0, "item_url": url}]

    async def no_delay():
        return None

    monkeypatch.setattr(edge, "browser", fake_browser)
    monkeypatch.setattr(edge, "collect", fake_collect)
    monkeypatch.setattr(edge, "delay", no_delay)
    monkeypatch.setattr(mgr, "schedule_next_search", lambda *_: None)
    monkeypatch.setattr(
        pricing_engine,
        "ingest_listings",
        lambda kit_id, platform, rows, source, checkpoint=None: {
            "batch_stats": {"raw": len(rows), "valid": len(rows), "filtered": 0}
        },
    )
    monkeypatch.setattr(sync_service, "_select", lambda *args, **kwargs: kits)

    async def scenario():
        job = mgr.trigger_sync(mode="edge_playwright", scope="watchlist", platforms=["xianyu"])
        await mgr.active[job["id"]].task
        final = sync_service.get_job(job["id"])
        assert final["status"] == "completed", final["message"]
        assert len(used_proxies) == 2
        assert used_proxies[0] == (1, "http://127.0.0.1:8001")
        assert used_proxies[1] == (2, "http://127.0.0.1:8002")
        assert 1 in mgr.account_pools["xianyu"].blacklist_status()
        assert "http://127.0.0.1:8001" in mgr.proxy_pool.blacklist_status()

    asyncio.run(scenario())


def test_real_playwright_three_xianyu_accounts_isolated(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(edge, "ROOT", tmp_path)
    monkeypatch.setenv("GUNPLA_HEADLESS", "1")

    async def scenario():
        for acct in (1, 2, 3):
            async with edge.browser("xianyu", acct) as page:
                await page.route(
                    "**/*",
                    lambda r: r.fulfill(content_type="text/html; charset=utf-8", body="<body>ok</body>"),
                )
                await page.goto("https://www.goofish.com/")
                await page.context.add_cookies(
                    [
                        {
                            "name": "cookie2",
                            "value": f"acct_{acct}_session",
                            "domain": ".goofish.com",
                            "path": "/",
                            "httpOnly": True,
                            "secure": True,
                            "sameSite": "Lax",
                        }
                    ]
                )

        assert goofish.list_saved_accounts(tmp_path, "xianyu") == [1, 2, 3]
        assert (tmp_path / "data" / "edge_profile").is_dir()
        assert (tmp_path / "data" / "profiles" / "xianyu-2").is_dir()
        assert (tmp_path / "data" / "profiles" / "xianyu-3").is_dir()

        for acct in (1, 2, 3):
            async with edge.browser("xianyu", acct) as page:
                cookies = await page.context.cookies("https://www.goofish.com/")
                by_name = {c["name"]: c["value"] for c in cookies}
                assert by_name.get("cookie2") == f"acct_{acct}_session"

    asyncio.run(scenario())
