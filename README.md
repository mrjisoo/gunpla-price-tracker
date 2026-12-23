<div align="center">

# 🤖 高达胶价雷达 · Gunpla Price Tracker

**给万代拼装胶佬用的本地开源胶价追踪看板 — 拒绝做冤大头，几算好价一眼锁定！**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Zero Node.js](https://img.shields.io/badge/Frontend-Zero%20Build%20%2B%20ECharts-F59E0B)](#项目结构)
[![Kits](https://img.shields.io/badge/Bandai%20Catalog-961%20Kits%20(RG%2FMG%2FPG)-E11D48)](#内置-961-款全量模型库)
[![PRs Welcome](https://img.shields.io/badge/PRs-Welcome!-brightgreen.svg)](#-一起打磨这个项目欢迎-pr--issue)

*覆盖 **RG / MG (含 Ver.Ka·MGEX) / PG (含 PGU)** 共 **961 款**万代官方拼装模型 · 实时汇率「几算」换算 · 反求购反配件低位聚类均价 · 每日走势曲线 · 100% 本地 SQLite 零云端依赖*

</div>

---

## 🎯 为什么做这个工具？

玩胶的都懂——万代拼装模型价格天天坐过山车：
- 再版一来，前脚 5.5 算、后脚 3.5 算；不盯盘容易高位接盘，天天手动搜闲鱼又累到不想拼胶。
- 闲鱼搜索页更是「雷区重重」：**求购/收货贴、补件/杀肉/空盒/定金、大班国产、素组二手、只挂 100 块的浮游炮支架**全混在一起，看均价完全失真。
- 同款明明有 200、201 的全新好价，混进几个 260、280 的挂高价，普通平均值立刻没法看。

**高达胶价雷达**就是为了彻底解决这些痛点而生的：
- **每天打开一眼看清「现在是几算」**：自动拉取实时 `JPY → CNY` 汇率（例如当前 `4.15 算`），低于汇率算自动亮绿标 **「好价」**，再配合 **7 日/30 日趋势曲线**判断是继续等等党还是直接冲！
- **只看真实全新未拼低位价**：四道规则把求购贴、补件、定金、国产、串款、引流低价全挡在外面，只对「最低价到 +4% 带宽内（最多前 5 条）」求**低位聚类均价**，点击价格标签还能**一键直达闲鱼原链接**下单。
- **完全本地运行，隐私可控**：所有历史价格和浏览器登录态只保存在你电脑的 `data/` 目录里，零 Node.js 构建、无需服务器，Windows 双击 `start.bat` 即开即用。

---

## ✨ 核心亮点

### 📦 内置 961 款全量模型库
按万代官方发售渠道分类，四色胶囊标签一眼区分：

| 比例 | 数量 | 涵盖子线 | 版本标签 |
| :--- | :---: | :--- | :--- |
| **RG** | 202 款 | 1/144 全编号通贩 + 限定 | 🔵 **通贩**（326 款） |
| **MG** | 688 款 | MG / 2.0 / Ver.Ka / Ver.RM / MGEX | 🟣 **PB网限**（343 款） |
| **PG** | 71 款 | PG / PGU（元祖·牛高达等） | 🟢 **基地限定**（83 款，含福冈 SIDE-F） |
| **合计** | **961 款** | 全部预置**税前日元定价**、中英文名与防串款词库 | 🟡 **展会/特别限定**（209 款） |

> 支持在界面随时新增、编辑、修正任意模型的日元定价、搜索词、目标算或版本分类。

### 🧮 实时汇率 &「几算」决策引擎
- 自动拉取实时日元汇率（支持多源降级与**手动汇率覆盖**），内置公式：
  $$\text{几算} = \frac{\text{人民币参考价}}{\text{税前日元发售价}} \times 100$$
- 支持 **按当前汇率算** 或 **自定义全局/单款目标算** 判定 `好价 (BUY_NOW)` / `接近 (WATCH)` / `偏高 (HIGH)`。

### 🛡️ 四道去噪防坑 + 低位聚类均价
1. **闲鱼求购 / 收货 / 展示贴自动拦截**：剔除「收 MG 自由」「180收」「高价回收」「只换不卖」「仅展示不出」等非出售贴（同时精准放行「个人收藏全新未拼」「不出盒控」「确认收货」等正常卖家描述）。
2. **全新未拼 & 正版万代校验**：闲鱼自动抓价强制校验标明「全新 / 未拼 / 未拆 / 未开封」，过滤定金、尾款、空盒、补件、杀肉、水贴、地台、素组二手、代工以及大班/高高/桃子等国产非万代。
3. **防串款 + 合理算力区间 + 反孤立引流低价**：严格校验比例与型号（搜 `MG 自由2.0` 绝不混入 `RG 自由`、`强袭自由`、`彩透/电镀/PB限定`）；自动剔除低于 `2.5 算` 的异常低价配件/占位，以及样本 `≥3` 条时明显偏低的孤立引流价。
4. **低位聚类均价（Low-Cluster Avg）**：按有效价格升序，仅取 **最低价至 `+4%` 区间内（最多前 5 条）** 求均值——例如 `[200, 201, 210, 270]` 自动只算 `200` 和 `201` 得 **`200.50`**，自动忽略高价离群值。
5. **100% 透明可溯源**：点开任意模型 → **「报价样本核验」**，每条链接为何被计入均价或因何被拦截清清楚楚，表格内还直接提供 **¥180 ↗** 购买直达按钮。

### 🔄 独立合规采集 & 趋势自动积累
- **闲鱼 / 拼多多完全解耦**：默认优先抓闲鱼，拼多多独立按需勾选，互不卡顿。
- **可见 Edge 登录态持久化**：首次扫码登录一次闲鱼即可，登录态保存在本地 `data/edge_profile`；支持 **单款抓价 / 当前页抓价 / 关注清单 / 今日未抓价（断点续抓）/ 暂无报价 / 按比例（RG·MG·PG）**，空结果页自动秒跳过且屏蔽「猜你喜欢」推荐污染，遇风控验证自动暂停交由人工处理。
- **打开网页每日自动补抓**：每日首次打开看板自动补抓关注清单中今日未更新的闲鱼模型，无需惦记，自动攒出 7 日 / 14 日 / 30 日 / 90 日双模式（几算 / 人民币）ECharts 走势曲线。
- **多渠道扩展**：自带 Edge / Chrome **Manifest V3 浏览器扩展**（`extension/`），同时预留 **万邦（Onebound）聚合 API** 与 **多多进宝** 接口。

---

## 🚀 3 分钟快速上手

### 环境要求
- **Python 3.11+**（推荐 Python 3.12）
- **Windows** 已安装 Microsoft Edge（macOS / Linux 可在安装依赖后运行 `playwright install chromium`）

### 云端与本地分离部署

同一套代码通过 `.env` 中的 `GUNPLA_ROLE` 选择角色。云端 `cloud` 提供行情、注册登录和个人关注，本地 `collector` 负责采集和增量同步。详见[双端部署说明](DEPLOY.md)。

### 安装与启动

```powershell
# 1. 克隆仓库
git clone https://github.com/mrjisoo/gunpla-price-tracker.git
cd gunpla-price-tracker

# 2. 创建虚拟环境并安装依赖
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

**Windows 直接双击根目录的 `start.bat`**（会自动启动服务并打开浏览器），或手动运行：

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8787
```

浏览器打开 **http://127.0.0.1:8787** 即可开始：
1. 点击首页 **「① 首次扫码登录闲鱼（仅需1次）」**，在弹出的 Edge 窗口完成扫码，回到网页点 **「我已完成登录」**；
2. 给心仪的模型点亮左侧 **☆ 关注**；
3. 点击 **「一键抓闲鱼」** / 单行 **「抓闲鱼」** / **「抓当前页闲鱼」**，或者在 **「手动更新 / 独立抓价」** 里使用 **「今日未抓价（断点续抓）」** 批量建库！

### 安装浏览器采集扩展（可选）
1. 在 Edge 打开 `edge://extensions`（或 Chrome 打开 `chrome://extensions`），打开右上角 **「开发者模式」**；
2. 点击 **「加载解压缩的扩展」**，选择本仓库的 `extension/` 文件夹（也可在看板右上角「采集插件指南」一键复制路径）。

---

## 🗂️ 项目结构

精简清晰、零前端打包工具，方便任何人直接看懂和二次开发：

```text
gunpla-price-tracker/
├── app/
│   ├── main.py                  # FastAPI 入口、APScheduler 定时调度与静态托管
│   ├── db.py                    # SQLite WAL 持久化与表结构初始化
│   ├── schemas.py               # Pydantic 模型与默认去噪黑名单
│   ├── data/catalog_seed.json   # 961 款万代 RG/MG/PG 官方模型库
│   ├── api/                     # REST 路由 (kits / ingest / sync / settings)
│   ├── collectors/              # 采集器 (Edge Playwright / 多多进宝 / 第三方API / 文本导入)
│   ├── services/                # 核心引擎 (模型库 / 汇率 / 去噪聚类 / 同步调度 / 演示数据)
│   └── static/                  # 零构建看板 (index.html / styles.css / app.js / 本地 ECharts)
├── extension/                   # Edge / Chrome Manifest V3 采集扩展
├── tests/                       # 59 项 Pytest 自动化测试（含 Playwright E2E）
├── start.bat                    # Windows 一键启动脚本
└── requirements.txt
```

### 运行测试

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

---

## 🤝 一起打磨这个项目（欢迎 PR & Issue！）

胶佬的快乐，独乐乐不如众乐乐！这个项目刚刚起步，还有很多好玩又实用的方向，**非常欢迎各位模型玩家和开发者一起来共建**：

- 🛒 **拼多多采集增强**：优化拼多多 PC/H5 适配、优惠券/百亿补贴折后价解析，或接入更多稳定数据源
- 🧱 **模型库扩充与纠错**：补充 **HG / EG / FM / MGSD / 30MM** 比例，或帮我们补充新发售套件、修正日元税前定价与别名搜索词（编辑 `app/data/catalog_seed.json` 即可提 PR！）
- 🔔 **好价提醒通知**：支持到达目标算时通过微信 / 飞书 / 钉钉 / Telegram / Server酱 / 桌面弹窗推送提醒
- 🐧 **跨平台体验优化**：完善 macOS / Linux 一键启动脚本与 Chromium 自动检测
- 📊 **数据可视化与导出**：增加同系列对比图、入手清单/堆积管理、持仓成本统计、CSV/Excel 导出
- 🐳 **Docker 部署支持**：提供开箱即用的 `Dockerfile` / `docker-compose.yml`（配合静默 API 模式长期挂机）

### 参与贡献超简单
1. **Fork** 本仓库并新建特性分支：`git checkout -b feat/your-idea`
2. 修改代码并跑通测试：`pytest -q`
3. 提交清晰的 **Pull Request**，或者直接开一个 **Issue** 聊聊你的想法、反馈抓价噪音样例、提模型库勘误！

---

## ⚠️ 免责声明与开源许可

- 本项目仅供模型玩家个人学习与本地价格记录使用，**不包含任何验证码破解、滑块绕过或反爬对抗逻辑**；请遵守各平台服务条款，合理控制采集频率。
- 本项目基于 [MIT License](LICENSE) 开源，欢迎 Star ⭐、Fork 和二次创作！
