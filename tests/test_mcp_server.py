import asyncio
import json
from datetime import date, timedelta
from typing import Any

import httpx
import pytest

from app.collector import app as collector_app
from app.fleet_client import FleetClient
from app.mcp_server import GunplaApiClient, create_mcp_server
from app.publisher import Publisher
from app.services.catalog_service import create_kit

EXPECTED_TOOLS = {
    "get_overview",
    "query_today_prices",
    "get_kit_detail",
    "list_buy_deals",
    "get_fx_rate",
    "start_collection",
    "list_sync_jobs",
    "control_sync_job",
    "get_fleet_status",
    "control_fleet_run",
    "get_settings",
    "update_settings",
    "set_fx_override",
    "update_kit",
    "manage_samples",
    "list_accounts",
    "manage_account_pool",
    "open_login_window",
    "manage_login_state",
    "get_cloud_sync_config",
    "update_cloud_sync_config",
    "export_quotes",
}

EXPECTED_RESOURCES = {
    "gunpla://overview",
    "gunpla://settings",
    "gunpla://accounts",
}


def _make_server(api_base: str = "http://testserver"):
    client = GunplaApiClient(
        api_base=api_base,
        transport=httpx.ASGITransport(app=collector_app),
    )
    return create_mcp_server(client=client)


def _decode_tool_result(result: Any) -> Any:
    assert not getattr(result, "is_error", False), f"MCP 工具返回错误: {result}"
    structured = getattr(result, "structured_content", None)
    if structured is not None:
        return structured
    content = getattr(result, "content", None) or []
    assert content, f"MCP 工具返回内容为空: {result}"
    text = getattr(content[0], "text", "")
    return json.loads(text)


def _call(server, name: str, arguments: dict[str, Any] | None = None) -> Any:
    return _decode_tool_result(asyncio.run(server.call_tool(name, arguments or {})))


def _read_resource(server, uri: str) -> Any:
    items = list(asyncio.run(server.read_resource(uri)))
    assert items, f"资源 {uri} 返回为空"
    raw = items[0].content
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return json.loads(raw)


def test_tools_and_resources_registered():
    server = _make_server()
    tools = asyncio.run(server.list_tools())
    resources = asyncio.run(server.list_resources())
    assert {t.name for t in tools} == EXPECTED_TOOLS
    assert len(tools) == 22
    assert {str(r.uri) for r in resources} == EXPECTED_RESOURCES


def test_overview_and_resources(kit):
    server = _make_server()
    overview = _call(server, "get_overview")
    assert overview["total_kits"] >= 1
    assert _read_resource(server, "gunpla://overview")["total_kits"] == overview["total_kits"]
    settings = _read_resource(server, "gunpla://settings")
    assert "default_metric" in settings
    accounts = _read_resource(server, "gunpla://accounts")
    assert "xianyu" in accounts and "pdd" in accounts


def test_today_prices_buy_deals_detail_and_samples(kit):
    yesterday_kit = create_kit(
        {
            "slug": "yesterday-only",
            "grade": "RG",
            "code": "Y1",
            "name_zh": "昨日测试",
            "msrp_jpy": 3000,
            "search_keyword_xianyu": "昨日测试",
            "search_keyword_pdd": "昨日测试",
            "match_tokens": ["昨日测试", "yesterday"],
        }
    )["id"]
    today_str = date.today().isoformat()
    yesterday_str = (date.today() - timedelta(days=1)).isoformat()

    server = _make_server()
    _call(server, "update_kit", {"kit_id": kit, "target_suan": 5.0, "is_watchlist": True})
    _call(
        server,
        "manage_samples",
        {
            "action": "add_manual",
            "kit_id": kit,
            "platform": "xianyu",
            "price_cny": 160,
            "title": "全新未拼 测试 #1",
            "capture_date": today_str,
        },
    )
    _call(
        server,
        "manage_samples",
        {
            "action": "add_manual",
            "kit_id": yesterday_kit,
            "platform": "xianyu",
            "price_cny": 150,
            "title": "全新未拼 昨日测试 #1",
            "capture_date": yesterday_str,
        },
    )

    today_only = _call(server, "query_today_prices", {"today_only": True})
    assert today_only["today"] == today_str
    assert {item["id"] for item in today_only["items"]} == {kit}

    all_priced = _call(server, "query_today_prices", {"today_only": False})
    assert {item["id"] for item in all_priced["items"]} == {kit, yesterday_kit}

    deals = _call(server, "list_buy_deals", {"today_only": True})
    assert {item["id"] for item in deals["items"]} == {kit}

    detail_by_id = _call(server, "get_kit_detail", {"kit_id": kit, "include_samples": True})
    assert detail_by_id["kit"]["id"] == kit
    assert "trend" in detail_by_id
    sample_rows = detail_by_id["samples"]["valid"]
    assert len(sample_rows) == 1

    detail_by_query = _call(server, "get_kit_detail", {"query": "昨日测试", "include_samples": False})
    assert detail_by_query["kit"]["id"] == yesterday_kit
    assert "samples" not in detail_by_query

    exported_json = _call(server, "export_quotes", {"format": "json", "scope": "all", "limit": 10})
    assert exported_json["total"] >= 2
    assert exported_json["returned"] >= 2

    exported_csv = _call(server, "export_quotes", {"format": "csv", "scope": "all", "limit": 10})
    assert exported_csv["total_lines"] >= 2
    assert "yesterday-only" in exported_csv["preview"] or "sample" in exported_csv["preview"]

    reagg = _call(server, "manage_samples", {"action": "reaggregate", "kit_id": kit})
    assert reagg is not None

    deleted = _call(
        server,
        "manage_samples",
        {"action": "delete", "kit_id": kit, "sample_id": sample_rows[0]["id"]},
    )
    assert deleted.get("deleted") is True


def test_settings_fx_accounts_and_cloud_status(kit):
    publisher = Publisher()
    publisher.fleet = FleetClient(publisher)
    previous = getattr(collector_app.state, "publisher", None)
    collector_app.state.publisher = publisher
    try:
        server = _make_server()

        fx = _call(server, "get_fx_rate")
        assert "suan_rate" in fx

        overridden = _call(server, "set_fx_override", {"suan_rate": 4.8})
        assert overridden["suan_rate"] == pytest.approx(4.8)
        cleared = _call(server, "set_fx_override", {"clear": True})
        assert cleared is not None

        updated = _call(
            server,
            "update_settings",
            {"changes": {"default_metric": "low_cluster"}, "reaggregate_all": True},
        )
        assert updated["settings"]["default_metric"] == "low_cluster"
        assert "reaggregate" in updated

        settings = _call(server, "get_settings")
        assert settings["default_metric"] == "low_cluster"

        accounts_before = _call(server, "list_accounts")
        before_ids = set(accounts_before["xianyu"]["all_accounts"])
        added = _call(server, "manage_account_pool", {"platform": "xianyu", "action": "add"})
        after_ids = set(added["xianyu"]["all_accounts"])
        new_account = max(after_ids - before_ids)

        toggled = _call(
            server,
            "manage_account_pool",
            {"platform": "xianyu", "action": "toggle", "account": new_account, "enabled": False},
        )
        assert new_account not in toggled["xianyu"]["enabled_accounts"]

        removed = _call(
            server,
            "manage_account_pool",
            {"platform": "xianyu", "action": "remove", "account": new_account},
        )
        assert new_account not in removed["xianyu"]["all_accounts"]

        pub = _call(server, "get_cloud_sync_config")
        assert "enabled" in pub and "mode" in pub

        fleet = _call(server, "get_fleet_status")
        assert isinstance(fleet, dict)
    finally:
        if previous is None and hasattr(collector_app.state, "publisher"):
            delattr(collector_app.state, "publisher")
        elif previous is not None:
            collector_app.state.publisher = previous


def test_sync_job_trigger_and_control(monkeypatch):
    from app.services import fx_service

    monkeypatch.setattr(
        fx_service,
        "refresh_rate",
        lambda *args, **kwargs: {"fx_date": date.today().isoformat(), "jpy_to_cny": 0.05, "suan_rate": 5.0},
    )
    server = _make_server()
    job = _call(server, "start_collection", {"mode": "fx_only", "scope": "watchlist"})
    assert "id" in job

    jobs = _call(server, "list_sync_jobs", {"limit": 10})
    assert jobs["count"] >= 1
    assert any(j["id"] == job["id"] for j in jobs["jobs"])

    controlled = _call(server, "control_sync_job", {"job_id": job["id"], "action": "cancel"})
    assert isinstance(controlled, dict)


def test_unreachable_backend_friendly_error():
    client = GunplaApiClient(api_base="http://127.0.0.1:1", timeout=1.0)
    server = create_mcp_server(client=client)
    with pytest.raises(Exception) as exc_info:
        asyncio.run(server.call_tool("get_overview", {}))
    message = str(exc_info.value)
    assert "无法连接" in message
    assert "127.0.0.1:1" in message
