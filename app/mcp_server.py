"""高达胶价雷达 MCP 服务端。

通过 HTTP 代理连接正在运行的本地采集端（或兼容 API 的服务），
向支持 Model Context Protocol 的客户端提供今日价格查询、采集调度、
账号池与登录态管理、后台配置、样本维护和报价导出等工具与只读资源。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

DEFAULT_API_BASE = "http://127.0.0.1:8787"
DEFAULT_TIMEOUT = 30.0
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
_ACTIVE_JOB_STATUSES = {"pending", "running", "paused", "waiting_login"}
_SNAPSHOT_SUMMARY_KEYS = (
    "snapshot_date",
    "min_price_cny",
    "min_suan",
    "low_cluster_avg_cny",
    "low_cluster_suan",
    "mainstream_price_cny",
    "mainstream_suan",
    "valid_count",
)
_COMPACT_KIT_KEYS = (
    "id",
    "slug",
    "grade",
    "code",
    "name_zh",
    "edition_type",
    "msrp_jpy",
    "is_watchlist",
    "target_suan",
    "price_cny",
    "suan",
    "fx_suan",
    "suan_delta",
    "buy_signal",
    "price_delta_7d",
)

PlatformFilter = Literal["all", "xianyu", "pdd"]
PlatformName = Literal["xianyu", "pdd"]
GradeFilter = Literal["all", "MG", "RG", "PG"]
EditionFilter = Literal["all", "regular", "pb_limited"]
MetricName = Literal["min", "low_cluster", "mainstream"]
SortOption = Literal[
    "suan_asc",
    "suan_delta_asc",
    "price_asc",
    "drop_7d_desc",
    "msrp_desc",
    "code_asc",
]
SyncScope = Literal[
    "all",
    "watchlist",
    "grade",
    "kit_ids",
    "priced",
    "unpriced",
    "missing_today",
    "regular",
    "pb_limited",
]
SyncMode = Literal["auto", "edge_playwright", "daily_all", "pdd_ddk", "fx_only"]


def _is_local_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in _LOCAL_HOSTS


def _extract_error_message(response: httpx.Response) -> str:
    content_type = response.headers.get("content-type", "")
    if "application/json" in content_type:
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if isinstance(payload, dict) and "detail" in payload:
            detail = payload["detail"]
            if isinstance(detail, str) and detail.strip():
                return f"接口返回错误（HTTP {response.status_code}）：{detail.strip()[:300]}"
            if isinstance(detail, list):
                parts: list[str] = []
                for item in detail[:5]:
                    if isinstance(item, dict):
                        loc = ".".join(str(x) for x in item.get("loc", []) if x != "body")
                        msg = str(item.get("msg", "参数无效"))
                        parts.append(f"{loc}: {msg}" if loc else msg)
                    else:
                        parts.append(str(item))
                if parts:
                    return f"参数校验失败（HTTP {response.status_code}）：{'；'.join(parts)}"
    return f"接口请求失败（HTTP {response.status_code}）"


def _snapshot_date(kit: dict[str, Any], platform: str = "all") -> str | None:
    """从 /api/kits 返回记录中提取对应平台的快照日期。"""
    snap = kit.get(platform)
    if isinstance(snap, dict) and snap.get("snapshot_date"):
        return str(snap["snapshot_date"])
    if platform == "all":
        dates = [
            str(s["snapshot_date"])
            for key in ("xianyu", "pdd")
            if isinstance((s := kit.get(key)), dict) and s.get("snapshot_date")
        ]
        if dates:
            return max(dates)
    return None


def _compact_snapshot(snap: Any) -> dict[str, Any] | None:
    if not isinstance(snap, dict):
        return None
    return {key: snap.get(key) for key in _SNAPSHOT_SUMMARY_KEYS}


def _compact_kit(kit: dict[str, Any], platform: str = "all") -> dict[str, Any]:
    """精简模型行情字段，减少 MCP 返回体体积。"""
    result = {key: kit.get(key) for key in _COMPACT_KIT_KEYS}
    result["snapshot_date"] = _snapshot_date(kit, platform)
    for key in ("xianyu", "pdd", "all"):
        result[key] = _compact_snapshot(kit.get(key))
    return result


class GunplaApiClient:
    """连接高达胶价雷达 HTTP 接口的异步客户端。"""

    def __init__(
        self,
        api_base: str | None = None,
        *,
        timeout: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        raw_base = api_base if api_base is not None else os.getenv("GUNPLA_API_BASE", DEFAULT_API_BASE)
        self.api_base = raw_base.rstrip("/")
        if timeout is None:
            timeout = float(os.getenv("GUNPLA_MCP_TIMEOUT", str(DEFAULT_TIMEOUT)))
        self.timeout = timeout
        self._transport = transport
        self._external_client = client

    def _build_client(self) -> httpx.AsyncClient:
        kwargs: dict[str, Any] = {
            "base_url": self.api_base,
            "timeout": self.timeout,
        }
        if self._transport is not None:
            kwargs["transport"] = self._transport
        if _is_local_url(self.api_base):
            # 避免系统全局代理拦截本机回环请求。
            kwargs["trust_env"] = False
        return httpx.AsyncClient(**kwargs)

    async def _send(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
    ) -> httpx.Response:
        clean_params = (
            {k: v for k, v in params.items() if v is not None} if params is not None else None
        )
        try:
            if self._external_client is not None:
                response = await self._external_client.request(
                    method, path, params=clean_params, json=json_body
                )
            else:
                async with self._build_client() as client:
                    response = await client.request(
                        method, path, params=clean_params, json=json_body
                    )
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            raise ToolError(
                f"无法连接到高达胶价雷达服务（{self.api_base}）。请确认本地服务已启动且地址配置正确。"
            ) from exc
        except httpx.HTTPError as exc:
            raise ToolError(f"请求高达胶价雷达服务时发生网络错误（{type(exc).__name__}）。") from exc

        if response.status_code >= 400:
            raise ToolError(_extract_error_message(response))
        return response

    async def request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
    ) -> Any:
        response = await self._send(method, path, params=params, json_body=json_body)
        if response.status_code == 204 or not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise ToolError(f"服务返回了无法解析的 JSON 数据（HTTP {response.status_code}）。") from exc

    async def request_text(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> str:
        response = await self._send(method, path, params=params)
        return response.text


def _as_pretty_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def create_mcp_server(
    api_base: str | None = None,
    *,
    client: GunplaApiClient | None = None,
) -> MCPServer:
    """创建并注册全部 MCP 工具与只读资源。"""
    api = client if client is not None else GunplaApiClient(api_base=api_base)
    server = MCPServer(
        name="gunpla-price-tracker",
        instructions=(
            "高达胶价雷达 MCP 服务端。可用于查询当日价格、低价好价、单款趋势与报价样本、"
            "启动与控制采集任务或云端多端任务、调整后台配置、管理账号池与登录态，以及导出报价。"
            "启动采集与修改配置类操作会直接作用于正在运行的本地服务。"
        ),
    )

    async def _query_kits(
        *,
        q: str = "",
        grade: GradeFilter = "all",
        edition_type: EditionFilter = "all",
        platform: PlatformFilter = "all",
        metric: MetricName = "mainstream",
        buy_only: bool = False,
        watchlist_only: bool = False,
        today_only: bool = True,
        limit: int = 30,
        sort: SortOption = "suan_asc",
    ) -> dict[str, Any]:
        safe_limit = max(1, min(int(limit), 200))
        rows = await api.request_json(
            "GET",
            "/api/kits",
            params={
                "q": q,
                "grade": grade,
                "edition_type": edition_type,
                "platform": platform,
                "metric": metric,
                "buy_only": buy_only,
                "watchlist_only": watchlist_only,
                "priced_only": True,
                "sort": sort,
            },
        )
        today_str = date.today().isoformat()
        if today_only:
            filtered = [k for k in rows if _snapshot_date(k, platform) == today_str]
        else:
            filtered = list(rows)
        items = [_compact_kit(k, platform) for k in filtered[:safe_limit]]
        return {
            "today": today_str,
            "today_only": today_only,
            "platform": platform,
            "metric": metric,
            "total_matched": len(filtered),
            "count": len(items),
            "items": items,
        }

    # --- 查询类工具 (5) ---

    @server.tool()
    async def get_overview() -> dict[str, Any]:
        """获取高达胶价雷达当前看板概览统计（模型总数、已报价数、好价数量、汇率等）。"""
        return await api.request_json("GET", "/api/overview")

    @server.tool()
    async def query_today_prices(
        q: str = "",
        grade: GradeFilter = "all",
        edition_type: EditionFilter = "all",
        platform: PlatformFilter = "all",
        metric: MetricName = "mainstream",
        buy_only: bool = False,
        watchlist_only: bool = False,
        today_only: bool = True,
        limit: int = 30,
        sort: SortOption = "suan_asc",
    ) -> dict[str, Any]:
        """查询当日（或最新）模型价格与几算。

        Args:
            q: 搜索关键词，支持中文名、英文名、编号或检索别名。
            grade: 比例筛选（all/MG/RG/PG）。
            edition_type: 版本筛选（all/regular/pb_limited）。
            platform: 平台筛选（all/xianyu/pdd）。
            metric: 价格指标（mainstream 主流价 / low_cluster 低位聚类均价 / min 最低价）。
            buy_only: 是否只返回达到好价标准的模型。
            watchlist_only: 是否只返回关注清单中的模型。
            today_only: 为 True 时只返回今日有快照的模型，为 False 时返回所有已有历史报价的模型。
            limit: 返回条数上限（1～200）。
            sort: 排序方式（suan_asc/suan_delta_asc/price_asc/drop_7d_desc/msrp_desc/code_asc）。
        """
        return await _query_kits(
            q=q,
            grade=grade,
            edition_type=edition_type,
            platform=platform,
            metric=metric,
            buy_only=buy_only,
            watchlist_only=watchlist_only,
            today_only=today_only,
            limit=limit,
            sort=sort,
        )

    @server.tool()
    async def get_kit_detail(
        kit_id: int | None = None,
        query: str | None = None,
        trend_days: int | Literal["all"] = 30,
        include_samples: bool = True,
        sample_platform: PlatformFilter = "all",
        sample_date: str | None = None,
    ) -> dict[str, Any]:
        """查询单个模型的详情、价格趋势和报价样本。

        Args:
            kit_id: 模型 ID；省略时必须提供 query 按关键词检索。
            query: 模型搜索关键词（名称、编号或 slug）。
            trend_days: 趋势范围天数，或传 "all" 查看全部有报价日期。
            include_samples: 是否同时返回报价样本列表。
            sample_platform: 样本平台筛选（all/xianyu/pdd）。
            sample_date: 可选的样本日期（YYYY-MM-DD）。
        """
        matched_candidates: list[dict[str, Any]] | None = None
        target_id = kit_id
        if target_id is None:
            term = (query or "").strip()
            if not term:
                raise ToolError("请提供 kit_id 或 query 参数。")
            matches = await api.request_json("GET", "/api/kits", params={"q": term})
            if not matches:
                raise ToolError(f"未找到匹配「{term}」的模型。")
            term_lower = term.lower()
            exact = next(
                (
                    item
                    for item in matches
                    if any(
                        str(item.get(field) or "").lower() == term_lower
                        for field in ("code", "slug", "name_zh", "name_en")
                    )
                ),
                None,
            )
            chosen = exact or matches[0]
            target_id = int(chosen["id"])
            if len(matches) > 1:
                matched_candidates = [
                    {
                        "id": m.get("id"),
                        "grade": m.get("grade"),
                        "code": m.get("code"),
                        "name_zh": m.get("name_zh"),
                        "slug": m.get("slug"),
                    }
                    for m in matches[:10]
                ]

        kit = await api.request_json("GET", f"/api/kits/{target_id}")
        trend = await api.request_json(
            "GET", f"/api/kits/{target_id}/trend", params={"days": trend_days}
        )
        result: dict[str, Any] = {"kit": kit, "trend": trend}
        if matched_candidates is not None:
            result["matched_candidates"] = matched_candidates
        if include_samples:
            sample_params: dict[str, Any] = {"platform": sample_platform}
            if sample_date:
                sample_params["date"] = sample_date
            result["samples"] = await api.request_json(
                "GET", f"/api/kits/{target_id}/samples", params=sample_params
            )
        return result

    @server.tool()
    async def list_buy_deals(
        grade: GradeFilter = "all",
        edition_type: EditionFilter = "all",
        platform: PlatformFilter = "all",
        metric: MetricName = "mainstream",
        watchlist_only: bool = False,
        today_only: bool = False,
        limit: int = 30,
    ) -> dict[str, Any]:
        """筛选当前达到好价标准（BUY_NOW）的模型，按低于目标算幅度升序排列。"""
        return await _query_kits(
            grade=grade,
            edition_type=edition_type,
            platform=platform,
            metric=metric,
            buy_only=True,
            watchlist_only=watchlist_only,
            today_only=today_only,
            limit=limit,
            sort="suan_delta_asc",
        )

    @server.tool()
    async def get_fx_rate(refresh: bool = False) -> dict[str, Any]:
        """查询当前日元兑人民币汇率与换算算率；refresh=True 时强制刷新最新汇率。"""
        if refresh:
            return await api.request_json("POST", "/api/fx/refresh")
        return await api.request_json("GET", "/api/fx/latest")

    # --- 采集调度与多端控制类工具 (5) ---

    @server.tool()
    async def start_collection(
        platforms: list[PlatformName] | None = None,
        scope: SyncScope = "watchlist",
        mode: SyncMode = "auto",
        grade: GradeFilter = "all",
        kit_ids: list[int] | None = None,
        start_paused: bool = False,
        use_cloud_fleet: bool = False,
    ) -> dict[str, Any]:
        """启动价格采集任务或仅刷新汇率。

        Args:
            platforms: 采集平台列表（xianyu / pdd），默认 ["xianyu"]。
            scope: 采集范围（watchlist/all/missing_today/unpriced/priced/regular/pb_limited/grade/kit_ids）。
            mode: 采集模式（auto/edge_playwright/daily_all/pdd_ddk/fx_only）。
            grade: 当 scope="grade" 时指定的比例（MG/RG/PG）。
            kit_ids: 当 scope="kit_ids" 时指定的模型 ID 列表。
            start_paused: 是否创建后先暂停。
            use_cloud_fleet: 为 True 时调用云端多端协作调度接口启动任务。
        """
        if scope == "grade" and grade == "all":
            raise ToolError('当 scope="grade" 时请指定具体比例（MG/RG/PG）。')
        if scope == "kit_ids" and not kit_ids:
            raise ToolError('当 scope="kit_ids" 时请提供非空的 kit_ids 列表。')
        payload = {
            "mode": mode,
            "scope": scope,
            "grade": grade,
            "kit_ids": list(kit_ids) if kit_ids else [],
            "start_paused": start_paused,
            "platforms": list(platforms) if platforms else ["xianyu"],
        }
        path = "/api/fleet/start" if use_cloud_fleet else "/api/sync/trigger"
        return await api.request_json("POST", path, json_body=payload)

    @server.tool()
    async def list_sync_jobs(limit: int = 15, active_only: bool = False) -> dict[str, Any]:
        """查看最近的本地采集任务列表与进度状态。"""
        safe_limit = max(1, min(int(limit), 500))
        jobs = await api.request_json("GET", "/api/sync/jobs", params={"limit": safe_limit})
        if active_only:
            jobs = [j for j in jobs if j.get("status") in _ACTIVE_JOB_STATUSES]
        return {"count": len(jobs), "jobs": jobs}

    @server.tool()
    async def control_sync_job(
        job_id: str,
        action: Literal["pause", "resume", "cancel"],
        account: int | None = None,
    ) -> dict[str, Any]:
        """控制指定采集任务：暂停（pause）、继续（resume，可指定恢复账号）或取消（cancel）。"""
        params = {"account": account} if (action == "resume" and account is not None) else None
        return await api.request_json("POST", f"/api/sync/jobs/{job_id}/{action}", params=params)

    @server.tool()
    async def get_fleet_status() -> dict[str, Any]:
        """查询云端多端协作采集的当前运行状态与各节点信息。"""
        return await api.request_json("GET", "/api/fleet")

    @server.tool()
    async def control_fleet_run(
        action: Literal["pause", "resume", "cancel"],
        run_id: int | None = None,
    ) -> dict[str, Any]:
        """控制云端多端协作采集运行：暂停、继续或取消；省略 run_id 时自动取当前活动任务。"""
        target_id = run_id
        if target_id is None:
            state = await api.request_json("GET", "/api/fleet")
            run = state.get("run") if isinstance(state, dict) else None
            if not isinstance(run, dict) or run.get("id") is None:
                raise ToolError("当前没有可控制的云端多端采集任务。")
            target_id = int(run["id"])
        return await api.request_json("POST", f"/api/fleet/{action}", json_body={"id": int(target_id)})

    # --- 后台配置、模型与样本管理类工具 (5) ---

    @server.tool()
    async def get_settings() -> dict[str, Any]:
        """读取当前后台全局配置（默认价格指标、目标算、采集间隔、账号轮换与代理设置等）。"""
        return await api.request_json("GET", "/api/settings")

    @server.tool()
    async def update_settings(
        changes: dict[str, Any],
        reaggregate_all: bool = False,
    ) -> dict[str, Any]:
        """修改后台全局配置项，并可选择立即重算全部模型的日快照价格。"""
        if not changes:
            raise ToolError("changes 不能为空。")
        updated = await api.request_json("PUT", "/api/settings", json_body=changes)
        if reaggregate_all:
            reagg = await api.request_json("POST", "/api/settings/reaggregate-all")
            return {"settings": updated, "reaggregate": reagg}
        return {"settings": updated}

    @server.tool()
    async def set_fx_override(
        suan_rate: float | None = None,
        jpy_to_cny: float | None = None,
        clear: bool = False,
    ) -> dict[str, Any]:
        """设置或清除手动汇率/算率覆盖值。"""
        body: dict[str, Any] = {"clear": clear}
        if suan_rate is not None:
            body["suan_rate"] = suan_rate
        if jpy_to_cny is not None:
            body["jpy_to_cny"] = jpy_to_cny
        if not clear and suan_rate is None and jpy_to_cny is None:
            raise ToolError("请提供 suan_rate 或 jpy_to_cny，或将 clear 设为 True。")
        return await api.request_json("POST", "/api/fx/override", json_body=body)

    @server.tool()
    async def update_kit(
        kit_id: int,
        is_watchlist: bool | None = None,
        target_suan: float | None = None,
        search_keyword_xianyu: str | None = None,
        search_keyword_pdd: str | None = None,
        notes: str | None = None,
        msrp_jpy: int | None = None,
    ) -> dict[str, Any]:
        """更新单个模型的关注状态、目标算、搜索关键词、备注或税前日元定价。"""
        changes: dict[str, Any] = {}
        if is_watchlist is not None:
            changes["is_watchlist"] = is_watchlist
        if target_suan is not None:
            changes["target_suan"] = target_suan
        if search_keyword_xianyu is not None:
            changes["search_keyword_xianyu"] = search_keyword_xianyu
        if search_keyword_pdd is not None:
            changes["search_keyword_pdd"] = search_keyword_pdd
        if notes is not None:
            changes["notes"] = notes
        if msrp_jpy is not None:
            changes["msrp_jpy"] = msrp_jpy
        if not changes:
            raise ToolError("请至少提供一个需要更新的字段。")
        return await api.request_json("PATCH", f"/api/kits/{kit_id}", json_body=changes)

    @server.tool()
    async def manage_samples(
        action: Literal["delete", "reaggregate", "add_manual"],
        kit_id: int,
        sample_id: int | None = None,
        platform: PlatformName = "xianyu",
        price_cny: float | None = None,
        title: str = "",
        seller_name: str = "",
        item_url: str = "",
        capture_date: str | None = None,
    ) -> dict[str, Any]:
        """维护指定模型的报价样本：新增手动报价、重算聚合价格或删除误判样本（启用云端同步时会排队同步删除）。"""
        if action == "delete":
            if sample_id is None:
                raise ToolError('删除样本时必须提供 sample_id。')
            return await api.request_json("DELETE", f"/api/kits/{kit_id}/samples/{sample_id}")
        if action == "reaggregate":
            return await api.request_json("POST", f"/api/kits/{kit_id}/reaggregate")
        if price_cny is None:
            raise ToolError('新增手动报价时必须提供 price_cny。')
        payload: dict[str, Any] = {
            "kit_id": kit_id,
            "platform": platform,
            "price_cny": price_cny,
            "title": title,
            "seller_name": seller_name,
            "item_url": item_url,
            "capture_date": capture_date,
        }
        return await api.request_json("POST", "/api/ingest/manual", json_body=payload)

    # --- 账号池与登录态管理类工具 (4) ---

    @server.tool()
    async def list_accounts() -> dict[str, Any]:
        """查询闲鱼与拼多多账号池状态、登录态可用情况与冷却信息。"""
        return await api.request_json("GET", "/api/sync/accounts")

    @server.tool()
    async def manage_account_pool(
        platform: PlatformName,
        action: Literal["add", "toggle", "remove", "clear_blacklist"],
        account: int | None = None,
        enabled: bool | None = None,
    ) -> dict[str, Any]:
        """管理采集账号池：新增账号（add）、启用/停用（toggle）、移除（remove）或解除冷却黑名单（clear_blacklist）。"""
        payload: dict[str, Any] = {"platform": platform, "action": action}
        if account is not None:
            payload["account"] = account
        if enabled is not None:
            payload["enabled"] = enabled
        return await api.request_json("POST", "/api/sync/account-pool", json_body=payload)

    @server.tool()
    async def open_login_window(
        platform: Literal["xianyu", "pdd", "both"] = "xianyu",
        account: int = 1,
    ) -> dict[str, Any]:
        """在本地采集机打开浏览器登录窗口，便于扫码或账号登录并自动保存登录态。"""
        return await api.request_json(
            "POST",
            "/api/sync/open-login",
            params={"platform": platform, "account": account},
        )

    @server.tool()
    async def manage_login_state(
        action: Literal["import", "delete"],
        platform: PlatformName = "xianyu",
        account: int = 1,
        content: str | None = None,
    ) -> dict[str, Any]:
        """导入或删除指定平台与账号的登录态 JSON 文件。返回结果中不会回显登录态原始内容。"""
        if action == "import":
            if not content or len(content.strip()) < 2:
                raise ToolError("导入登录态时必须提供有效的 JSON 字符串 content。")
            result = await api.request_json(
                "POST",
                "/api/sync/login-state",
                json_body={"platform": platform, "account": account, "content": content},
            )
            return {"action": "import", "platform": platform, "account": account, "result": result}
        result = await api.request_json(
            "DELETE",
            "/api/sync/login-state",
            params={"platform": platform, "account": account},
        )
        return {"action": "delete", "platform": platform, "account": account, "result": result}

    # --- 云端同步与报价导出类工具 (3) ---

    @server.tool()
    async def get_cloud_sync_config() -> dict[str, Any]:
        """查看当前本地采集端与云端行情站的同步配置与连接状态。"""
        return await api.request_json("GET", "/api/publication")

    @server.tool()
    async def update_cloud_sync_config(
        enabled: bool | None = None,
        mode: Literal["solo", "primary", "worker"] | None = None,
        name: str | None = None,
        url: str | None = None,
        interval: int | None = None,
        token: str | None = None,
        test_only: bool = False,
        trigger_full: bool = False,
    ) -> dict[str, Any]:
        """更新云端同步配置、测试连接或触发一次全量同步。token 省略时保留服务端已有密钥。"""
        if trigger_full:
            return await api.request_json("POST", "/api/publication/full")
        current = await api.request_json("GET", "/api/publication")
        if not isinstance(current, dict):
            raise ToolError("未能读取当前云端同步配置。")
        payload = {
            "url": current.get("url", "") if url is None else url,
            "enabled": bool(current.get("enabled", False)) if enabled is None else enabled,
            "mode": current.get("mode", "solo") if mode is None else mode,
            "name": current.get("name", "采集端") if name is None else name,
            "interval": int(current.get("interval", 60)) if interval is None else interval,
            "token": token if token is not None else "",
        }
        path = "/api/publication/test" if test_only else "/api/publication"
        return await api.request_json("POST" if test_only else "PUT", path, json_body=payload)

    @server.tool()
    async def export_quotes(
        format: Literal["json", "csv"] = "json",
        scope: Literal["valid", "all"] = "valid",
        platform: PlatformFilter = "all",
        limit: int = 100,
    ) -> dict[str, Any]:
        """导出原始报价数据（返回 JSON 记录预览或 CSV 文本预览）。"""
        safe_limit = max(1, min(int(limit), 1000))
        text = await api.request_text(
            "GET",
            "/api/ingest/export",
            params={"format": format, "scope": scope, "platform": platform},
        )
        if format == "json":
            rows = json.loads(text)
            if not isinstance(rows, list):
                raise ToolError("导出接口返回了非数组格式的 JSON。")
            preview = rows[:safe_limit]
            return {
                "format": "json",
                "scope": scope,
                "platform": platform,
                "total": len(rows),
                "returned": len(preview),
                "items": preview,
            }
        lines = text.splitlines()
        return {
            "format": "csv",
            "scope": scope,
            "platform": platform,
            "total_lines": max(0, len(lines) - 1),
            "preview": "\n".join(lines[: safe_limit + 1]),
        }

    # --- 只读 MCP 资源 (3) ---

    @server.resource("gunpla://overview", mime_type="application/json")
    async def resource_overview() -> str:
        """只读资源：看板概览 JSON。"""
        return _as_pretty_json(await api.request_json("GET", "/api/overview"))

    @server.resource("gunpla://settings", mime_type="application/json")
    async def resource_settings() -> str:
        """只读资源：当前后台配置 JSON。"""
        return _as_pretty_json(await api.request_json("GET", "/api/settings"))

    @server.resource("gunpla://accounts", mime_type="application/json")
    async def resource_accounts() -> str:
        """只读资源：采集账号池与登录态状态 JSON。"""
        return _as_pretty_json(await api.request_json("GET", "/api/sync/accounts"))

    return server


mcp = create_mcp_server()


def main() -> None:
    parser = argparse.ArgumentParser(description="高达胶价雷达 MCP 服务端")
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http", "sse"),
        default="stdio",
        help="传输协议，默认 stdio",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP/SSE 监听地址，默认 127.0.0.1")
    parser.add_argument("--port", type=int, default=8789, help="HTTP/SSE 监听端口，默认 8789")
    parser.add_argument("--api-base", default=None, help="后端 API 地址，默认读取 GUNPLA_API_BASE 或 http://127.0.0.1:8787")
    args = parser.parse_args()

    server = create_mcp_server(api_base=args.api_base) if args.api_base else mcp
    if args.transport == "stdio":
        # stdio 模式下严禁向 stdout 写入任何非协议输出。
        server.run(transport="stdio")
    else:
        print(
            f"启动 Gunpla Price Tracker MCP 服务端 ({args.transport}) at http://{args.host}:{args.port}",
            file=sys.stderr,
        )
        server.run(transport=args.transport, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
