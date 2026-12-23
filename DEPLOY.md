# 云端行情与本地采集

云端与采集端建议使用同一版本的 main 分支代码，在各自项目根目录创建 .env。开发测试可使用 dev 分支。进程环境变量优先，修改后重启对应服务。未配置时沿用本地采集端，关闭外发。一个云端库可以连接多个采集端。

## 共享密钥

在可信终端运行一次，将结果分别填入两端的 GUNPLA_SYNC_TOKEN。示例中的空值需要替换。不要提交 .env 或将密钥放入前端代码。

```sh
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

## 云服务器

在服务器上用 Python 3.11 或更新版本运行以下命令。云端无需安装浏览器。

```sh
git clone --branch main https://github.com/mrjisoo/gunpla-price-tracker.git
cd gunpla-price-tracker
python3 -m venv .venv
.venv/bin/python -m pip install fastapi 'uvicorn[standard]' 'pydantic>=2' python-dotenv httpx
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
GUNPLA_NODE_MODE=worker
GUNPLA_SYNC_ENABLED=1
GUNPLA_NODE_NAME=采集端
GUNPLA_CLOUD_URL=https://prices.example.com
GUNPLA_SYNC_TOKEN=
GUNPLA_SYNC_SECONDS=5
```

```sh
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8787
```

本地只启动一个进程，避免重复调度。进入设置的「汇率与数据」查看同步状态。连接失败时检查域名、证书、密钥和代理配置。本机联调可将云端启动在另一端口，地址使用 http://127.0.0.1:8788。

## 云端汇总

每台设备单独安装并设置设备名。只复制配置文件，避免复制本地数据库中的设备标识或浏览器登录资料。

- worker 模式下，任一采集端都能提交任务请求。服务器按在线设备分派并管理进度。设备离线超过 45 秒后，未完成的任务可由其他设备接手。
- primary 同样只采集并上报。需要本机定时发起采集时可选此模式。服务器汇总无需任何指定设备在线。
- 设备临时缓存待上报的商品标题、卖家、价格、成色与商品链接。服务器负责匹配、去重、计算平台价与综合价、更新网站。浏览器登录资料留在本机。
- solo 保留独立使用及旧版快照上传。云端已汇总的模型禁止整份快照覆盖。
