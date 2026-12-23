# 云端行情与本地采集

两台机器均使用 dev 分支，在项目根目录创建 .env。进程环境变量优先，修改后重启对应服务。未配置时沿用本地采集端，关闭外发。每个云端库使用一个采集端。

## 共享密钥

在可信终端运行一次，将结果分别填入两端的 GUNPLA_SYNC_TOKEN。示例中的空值需要替换。不要提交 .env 或将密钥放入前端代码。

```sh
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

## 云服务器

在服务器上用 Python 3.11 或更新版本运行以下命令。云端无需安装浏览器。

```sh
git clone --branch dev https://github.com/mrjisoo/gunpla-price-tracker.git
cd gunpla-price-tracker
python3 -m venv .venv
.venv/bin/python -m pip install fastapi 'uvicorn[standard]' 'pydantic>=2' python-dotenv
cp .env.example .env
chmod 600 .env
```

编辑 .env，仅需以下配置。将数据库放在持久化目录并定期备份，账户和关注关系存放在该文件中。

```dotenv
GUNPLA_ROLE=cloud
GUNPLA_SYNC_TOKEN=
GUNPLA_CLOUD_DB=data/cloud.db
```

启动后在本机检查路由。确认第一个请求返回行情 JSON，第二个返回 404，再接入 HTTPS 反向代理。可用 systemd 托管同一启动命令，工作目录设为项目根目录。

```sh
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8787
# 在另一个终端执行
curl http://127.0.0.1:8787/api/market
curl -i http://127.0.0.1:8787/api/settings
```

例如将域名指向服务器，在 Caddyfile 中使用实际域名，保留 Authorization 请求头。仅对外开放 HTTPS 和证书签发所需的 HTTP 端口。不要公开项目目录、数据库、.env 或采集端端口。

```caddy
prices.example.com {
    encode gzip
    reverse_proxy 127.0.0.1:8787
}
```

## 本地采集端

沿用原有浏览器环境和 data/gunpla.db。在本机应用运行目录（包含 app/main.py）放置 .env，填入实际网站根地址和同一密钥。

```dotenv
GUNPLA_ROLE=collector
GUNPLA_CLOUD_URL=https://prices.example.com
GUNPLA_SYNC_TOKEN=
GUNPLA_SYNC_SECONDS=5
```

```sh
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8787
```

本地只启动一个进程，避免重复调度。进入设置的「汇率与数据」查看同步状态。连接失败时检查域名、证书、密钥和代理配置。本机联调可将云端启动在另一端口，地址使用 http://127.0.0.1:8788。

## 数据范围与验收

- 采集端主动连接云端。启动时对比云端摘要，每 5 秒检查已提交的通贩行情，每批最多 20 款。断网时保留本地数据并退避重试，重启后仍会补发差异。每分钟重新核对云端摘要。
- 每款以 slug 为标识，更新基础资料及近 30 天的综合、闲鱼和拼多多汇总价。重复推送会覆盖该模型的快照，不改变关注关系。含演示数据的模型日期整天跳过。删除本地模型不会自动删除云端模型。
- 云端不接收浏览器登录状态、代理、卖家、商品原文及本地关注。游客可浏览行情，注册后可关注和取消关注。用户关注仅用于个人筛选，不会触发本地抓价。请在本地选择要定时采集的模型。
- 用户端前台每 15 秒检查更新。可在本地录入一笔有效样本，核对网站对应模型的价格明细，再用另一个账户检查关注列表。
