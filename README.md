<div align="center">

# 🤖 高达胶价雷达 · Gunpla Price Tracker

**面向万代拼装模型玩家的开源胶价追踪工具 — 实时汇率几算换算、主流价与低位价参考、多账号采集与云端行情分离部署。**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Zero Node.js](https://img.shields.io/badge/Frontend-Zero%20Build%20%2B%20ECharts-F59E0B)](#项目结构)
[![PRs Welcome](https://img.shields.io/badge/PRs-Welcome!-brightgreen.svg)](#参与贡献)

</div>

---

## 🎯 为什么做这个工具？

玩胶的都懂——万代拼装模型价格天天坐过山车。

- 再版一来，前脚 5.5 算、后脚 3.5 算。不盯盘容易高位接盘，天天手动搜闲鱼又累到不想拼胶。
- 闲鱼搜索页更是「雷区重重」，**求购/收货贴、补件/杀肉/空盒/定金、大班国产、素组二手、只挂 100 块的浮游炮支架**全混在一起，看均价完全失真。
- 同款明明有 200、201 的全新好价，混进几个 260、280 的挂高价，普通平均值立刻没法看。

**高达胶价雷达**就是为了这些痛点而生的。

- **每天打开一眼看清「现在是几算」**。自动拉取日元兑人民币汇率，按当前汇率或自定义目标算提示好价，再配合实际有报价日期的历史趋势，判断是继续等等党还是直接冲。
- **过滤无关报价，寻找全新未拼的合理价格**。通过模型匹配、成色校验和价格区间等规则过滤求购贴、补件、定金、国产、串款及引流低价，同时提供主流价、低位聚类均价和最低价，支持从闲鱼、拼多多原商品链接核对报价。
- **让查价更轻松，隐私可控**。支持本地独立运行，也可将多个采集端连接到云端统一汇总，浏览和关注模型价格。浏览器登录态保存在采集设备上，用户可以自行管理部署地址及同步配置。

---

## 核心功能

### 模型收录与多级检索词库
- 以种子库 `app/data/catalog_seed.json`（涵盖 RG / MG / PG，含税前日元定价与封绘资源 `app/static/covers/`）为基础，当前收录 **669 款模型**，其中通贩 326 款、PB 网限 343 款（`regular` / `pb_limited`）。支持在模型库按版本和比例筛选，或仅采集通贩、PB 网限及关注清单。
- 集成高达 WIKI 检索词库 `app/services/search_names.json`，支持多级中文短词与别名候选生成，自动清理冗余机身编号与超长活动前缀。
- 标题匹配同时支持同义词、组合词无序命中、罗马数字与比例边界校验，并输出 **匹配置信度与命中依据**，方便在模型详情中核验样本。
- 支持在模型详情页手动编辑定价、搜索词和目标算，已修改的记录不会被种子数据覆盖。

### 汇率换算与多指标参考价
- 自动拉取实时 `JPY → CNY` 汇率（支持多源降级和手动覆盖），按公式计算几算：
  $$\text{几算} = \frac{\text{人民币参考价}}{\text{税前日元发售价}} \times 100$$
- 支持 3 种参考价指标随时切换：
  - **主流价（默认）**：对有效售价先按四分位距（IQR）去除极端离群值，再计算双侧 15% 截尾均值（样本少于 5 条时取中位数或均值），减少个别极低价或极高价干扰。
  - **低位聚类均价**：按有效价格升序，仅取最低价至 `+4%` 带宽内（最多前 5 条）求均值。
  - **最低价**：当期有效样本中的最低价格。
- **主页价格卡片**以两行文字分别显示闲鱼和拼多多的参考价、几算与最低价，卡片底部突出显示两平台当日有效样本的综合参考价及好价状态。各平台价格固定为单行文字，没有有效报价的平台显示「暂无报价」。支持切换价格指标和按当前汇率算或自定义全局/单款目标算判定好价（`BUY_NOW`）/ 接近（`WATCH`）/ 偏高（`HIGH`）。
- **价格趋势**同时展示综合、闲鱼和拼多多，可在人民币价格与几算之间切换。默认显示全部有有效报价的日期，跳过无报价日，并按历史报价数量提供最近 14、30、90 个报价日的范围筛选。
- 报价过滤依次拦截：求购/收货/展示贴、未标明全新未拼（闲鱼）、黑名单关键词（定金、空盒、补件、国产、素组等）、跨比例/限定版串款、异常算力区间与孤立引流低价。
- 模型详情支持查看报价原始链接、匹配置信度与拦截原因。采集端可删除本地误判样本，通过 `DELETE /api/kits/{kit_id}/samples/{sample_id}` 立即重新聚合当日价格。启用云端同步后，删除记录也会通过 `POST /api/publication/delete-samples` 上传，云端删除对应样本并重新计算该日价格。网络失败时会保留待同步记录，后续自动重试。

### 闲鱼与拼多多采集能力
- **闲鱼（`app/collectors/goofish_monitor.py`）**：通过真实 Chrome/Chromium 拦截搜索接口 `mtop.taobao.idlemtopsearch.pc.search` 的 JSON 响应（网页卡片提取作为兜底），将 `fishTags` / `cpvLabels` 写入成色标签；登录态完整持久化至本地 `data/login_states/xianyu-{account}.json`（`0600` 权限，兼容 Playwright `storage_state` 与 `ai-goofish-monitor` 扩展导出 JSON，支持 Linux 无头运行）。
- **拼多多（`app/collectors/pdd_monitor.py`）**：先打开手机版首页 `https://mobile.yangkeduo.com/`，通过搜索入口输入关键词并提交，监听提交后的搜索接口响应解析完整标题、`min_group_price` 与规范商品链接（`goods.html?goods_id=...`），接口未命中时回退页面卡片提取；遇到 HTTP 403/429/503、登录/验证或操作超时时，自动对敏感区域打码截图并保存诊断日志至 `data/diagnostics/pdd/`（保留最近 50 份）。
- **多账号轮换池与随机间隔**：
  - 解除原有的双账号限制，支持任意数量独立账号配置（`POST /api/sync/account-pool`），持久化状态并支持新增、启用/停用、移除与解除冷却。
  - 登录失败、风控验证、连续异常或浏览器意外关闭时，自动将当前未完成模型放回队列头部、按 TTL 冷却故障账号（风控时同步冷却所用代理），并切换到其他可用账号继续采集。
  - 拼多多页面解析异常、浏览器关闭或启动异常时保留当前模型，单账号依次等待至少 30、60、120 秒后自动重启浏览器。连续恢复失败后等待用户检查并继续。业务繁忙和 HTTP 429 仅冷却发生异常的账号，遵守 Retry-After（默认至少 600 秒）并在结束后自动续采。其他账号保持各自的采集间隔，人工身份验证仍需用户确认。
  - 支持配置轮换模式（`on_failure`、`round_robin`、`random`、`parallel`）、最大并发账号数、失败冷却时间、代理池以及闲鱼/拼多多各自的随机等待间隔（默认 3～30 秒）。
- **断点续采与报价导入导出**：持久化采集进度并在前端展示实时速度与预计剩余时间；支持 `GET /api/ingest/export` 导出 CSV / JSON（含表格公式注入转义）及批量导入去重。
- **其他渠道**：保留 Manifest V3 浏览器采集扩展（`extension/`）、多多进宝官方接口（`pdd_ddk`）与第三方聚合接口（`third_party_api`）。

### 云端用户站与多端协作采集
同一份代码通过根目录 `.env` 中的 `GUNPLA_ROLE` 区分运行角色（模板见 `.env.example`，详细部署步骤见 [DEPLOY.md](DEPLOY.md)）：

- **云端用户站（`GUNPLA_ROLE=cloud`，`app/cloud.py`）**：不加载浏览器、调度器和采集路由，提供独立前端页面（`app/static/cloud/`）、用户注册登录（scrypt 密码哈希、IP 限流、HttpOnly Cookie、CSP 防护）、个人关注清单（`PUT /api/watch`）和带 `ETag` 缓存的行情查询接口。
- **多端协作调度与云端聚合（`app/fleet.py`、`app/fleet_client.py`、`app/cloud_pricing.py`、`app/cloud_views.py`）**：
  - 云端维护统一的任务队列和 45 秒租约机制，采集节点约每 3 秒上报心跳、可用账号容量和已完成模型的原始结果。云端按容量动态追加待采集模型，并在同一事务内完成匹配、去重、指标重算与网站更新。节点离线超时后，未完成任务会自动回收并重新分派。
  - 同一租约内的新增模型直接进入现有采集队列，账号可以复用已打开的浏览器会话，减少分批任务之间的浏览器启动开销。支持 PB 网限的采集端通过心跳声明版本能力，云端仅将 PB 网限任务分给已升级的设备。
  - 本地采集端（`GUNPLA_ROLE=collector`）支持三种节点模式：`worker`（协作端，向云端领任务并上报）、`primary`（主采集端，可发起定时采集）、`solo`（单机独立使用或按摘要哈希增量上传快照）。
- **用户端行情展示**每 15 秒自动刷新。按模型标识更新变化的报价，保留已经加载的封绘和卡片节点，减少刷新时的闪烁。支持居中查看模型详情、价格趋势和原始商品链接。
- **隐私与配置安全**：所有真实域名、密钥、数据库、浏览器登录态和诊断截图均只保存在本地 `.env` 与 `data/` 目录中，并已加入 `.gitignore`，严禁提交到仓库。

---

## 快速上手

### 环境要求
- **Python 3.11+**（推荐 Python 3.12）
- 本地采集模式需要 **Google Chrome / Microsoft Edge** 或 Playwright Chromium（macOS / Linux 可在安装依赖后执行 `playwright install chromium`）；云端展示站无需浏览器。

### 1. 安装依赖

日常安装使用主分支 `main`，开发与试验使用 `dev` 分支。

```sh
git clone --branch main https://github.com/mrjisoo/gunpla-price-tracker.git
cd gunpla-price-tracker
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

（Windows 将 `.venv/bin/python` 替换为 `.\.venv\Scripts\python.exe`。）

### 2. 配置环境变量（可选）

仅在本机独立使用时可以跳过。需要对接云端站或多端协作采集时，复制模板并填写实际值（不要提交 `.env`）：

```sh
cp .env.example .env
chmod 600 .env
```

生成随机同步密钥（至少 32 位）：

```sh
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

完整配置与反向代理示例见 [DEPLOY.md](DEPLOY.md)。

### 3. 启动服务

- **macOS**：双击根目录 `启动.command`，或手动运行 uvicorn。
- **Windows**：双击根目录 `start.bat`，或手动运行 uvicorn。
- **命令行 / Linux / 云端**：

```sh
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8787
```

本地采集端打开 `http://127.0.0.1:8787` 后，在「设置」中登录或导入登录态 JSON，再从主页或同步弹窗发起采集（支持关注清单、今日未抓价断点续抓、暂无报价、按比例与通贩/PB 网限等范围）。

### 安装浏览器采集扩展（可选）
1. 在浏览器打开 `edge://extensions` 或 `chrome://extensions`，启用开发者模式。
2. 点击「加载解压缩的扩展」，选择本仓库的 `extension/` 目录。

---

## MCP 服务端

项目提供基于官方 `mcp>=2.0`（`MCPServer`）的 MCP 服务端 `app/mcp_server.py`，通过 HTTP 代理连接正在运行的本地采集端（默认 `http://127.0.0.1:8787`），与网页端共享实时采集队列、浏览器会话与数据库状态。

### 安装与环境变量
依赖已包含在 `requirements.txt`（`mcp>=2.0`），安装后可通过以下环境变量配置连接目标：
- `GUNPLA_API_BASE`：后端服务地址，默认 `http://127.0.0.1:8787`（本机回环地址自动绕过系统代理）
- `GUNPLA_MCP_TIMEOUT`：单次 HTTP 请求超时秒数，默认 `30`

### 启动方式

- **stdio 模式（推荐给桌面 AI 客户端）**：

```sh
.venv/bin/python -m app.mcp_server
```

- **streamable-http 模式**：

```sh
.venv/bin/python -m app.mcp_server --transport streamable-http --host 127.0.0.1 --port 8789
```

（也支持 `--transport sse` 与 `--api-base http://127.0.0.1:8787` 参数。）

### MCP 客户端配置示例

将占位路径替换为你的实际安装目录：

```json
{
  "mcpServers": {
    "gunpla-price-tracker": {
      "command": "/path/to/.venv/bin/python",
      "args": ["-m", "app.mcp_server"],
      "cwd": "/path/to/gunpla-price-tracker",
      "env": {
        "GUNPLA_API_BASE": "http://127.0.0.1:8787"
      }
    }
  }
}
```

### 已提供工具（22 项）与只读资源（3 项）

- **价格与概览查询**：`get_overview`、`query_today_prices`（默认仅返回今日有快照的模型，支持主流价/低位聚类均价/最低价）、`get_kit_detail`（含趋势与报价样本）、`list_buy_deals`、`get_fx_rate`
- **采集调度与多端控制**：`start_collection`（支持本地采集或云端多端协作任务）、`list_sync_jobs`、`control_sync_job`、`get_fleet_status`、`control_fleet_run`
- **后台配置、模型与样本维护**：`get_settings`、`update_settings`（可选立即重算全部快照）、`set_fx_override`、`update_kit`、`manage_samples`（新增手动报价/重算聚合/删除误判样本）
- **账号池与登录态管理**：`list_accounts`、`manage_account_pool`、`open_login_window`、`manage_login_state`（导入或删除，不在返回内容中回显登录态）
- **云端同步与报价导出**：`get_cloud_sync_config`、`update_cloud_sync_config`（支持测试连接、保留现有密钥及触发全量同步）、`export_quotes`
- **只读资源**：`gunpla://overview`、`gunpla://settings`、`gunpla://accounts`

---

## 项目结构

```text
gunpla-price-tracker/
├── app/
│   ├── main.py                    # 按 GUNPLA_ROLE 分发 collector / cloud 应用
│   ├── collector.py               # 本地采集端 FastAPI 入口、多端客户端与云端设置接口
│   ├── cloud.py                   # 云端只读行情站 FastAPI 入口、账户与关注接口
│   ├── mcp_server.py              # MCP 服务端（代理本地 HTTP API，提供查询/采集/配置工具）
│   ├── fleet.py                   # 云端多节点任务队列、心跳与租约调度
│   ├── fleet_client.py            # 本地多端客户端与 fleet_outbox 上报
│   ├── cloud_pricing.py           # 云端原始样本入库与统一日快照聚合
│   ├── cloud_views.py             # 云端看板投影查询接口
│   ├── publisher.py               # 增量快照上传与规范商品链接清洗
│   ├── public_data.py             # 公开行情与样本数据结构校验
│   ├── db.py                      # SQLite WAL 初始化与表结构迁移
│   ├── schemas.py                 # Pydantic 模型、黑名单与轮换/间隔配置
│   ├── data/catalog_seed.json     # 万代 RG/MG/PG 种子模型库
│   ├── api/                       # REST 路由 (kits / ingest / sync / settings)
│   ├── collectors/                # 闲鱼/拼多多/多多进宝/第三方 API/文本导入采集器
│   ├── services/                  # 模型库/检索词库/汇率/定价引擎/轮换池/同步调度
│   └── static/                    # 零构建前端 (主看板 / cloud/ / ECharts / covers/)
├── extension/                     # Manifest V3 浏览器采集扩展
├── tests/                         # Pytest 自动化测试与校验脚本
├── .env.example                   # 环境变量配置模板（不含真实配置）
├── DEPLOY.md                      # 云端行情站与多端采集部署说明
├── 启动.command                   # macOS 启动脚本
├── start.bat                      # Windows 启动脚本
└── requirements.txt
```

### 运行测试

```sh
.venv/bin/python -m pytest -q
```

---

## 参与贡献

欢迎通过 Issue 或 Pull Request 参与改进：
1. Fork 本仓库并新建分支：`git checkout -b feat/your-idea`
2. 修改代码并运行测试验证
3. 提交 Pull Request 前确认未包含 `.env`、`data/`、`*.db` 或个人登录态文件

---

## 免责声明与开源许可

- 本项目仅供个人学习、研究与价格记录使用，不包含验证码破解或绕过逻辑。请遵守各平台服务条款，合理控制采集频率。
- 本项目基于 [MIT License](LICENSE) 开源。
